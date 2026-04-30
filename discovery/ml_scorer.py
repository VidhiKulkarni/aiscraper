"""Train / predict startup-vs-spam from human_label in SQLite (optional scikit-learn)."""

from __future__ import annotations

import pickle
from pathlib import Path
from typing import Any

from discovery.config import DATA_DIR, DEFAULT_DB_PATH
from discovery.database import db_session

_MODEL_PATH = Path(DATA_DIR) / "ml_model.pkl"
_MIN_SAMPLES = 12


def _features(row: dict[str, Any]) -> list[float]:
    ws = row.get("website_status") or ""
    alive = 1.0 if ws == "alive" else 0.0
    ai = float(row.get("ai_keyword_score") or 0)
    cq = float(row.get("content_quality_score") or 0)
    about = 1.0 if row.get("has_about_page") in (1, True) else 0.0
    hire = 1.0 if row.get("has_hiring_page") in (1, True) else 0.0
    gh = 1.0 if row.get("has_github_link") in (1, True) else 0.0
    mx = 1.0 if row.get("has_mx_valid_email") in (1, True) else 0.0
    div = float((row.get("ai_signals") or {}).get("keyword_diversity") or 0)
    age = row.get("domain_age_days")
    age_f = float(age) if isinstance(age, (int, float)) and age >= 0 else -1.0
    excerpt_len = min(500.0, float(len(row.get("text_excerpt") or "")))
    title_len = min(200.0, float(len(row.get("html_title") or "")))
    return [alive, ai, cq, about, hire, gh, mx, div, age_f, excerpt_len, title_len]


class MLPredictor:
    def __init__(self, db_path: str = DEFAULT_DB_PATH, model_path: Path | None = None):
        self.db_path = db_path
        self.model_path = model_path or _MODEL_PATH
        self._model = None
        self._load()

    def _load(self) -> None:
        if not self.model_path.is_file():
            return
        try:
            with open(self.model_path, "rb") as f:
                self._model = pickle.load(f)
        except Exception:
            self._model = None

    def model_exists(self) -> bool:
        return self._model is not None

    def predict_real_proba(self, domain_data: dict[str, Any]) -> float | None:
        if not self._model:
            return None
        try:
            X = [_features(domain_data)]
            proba = self._model.predict_proba(X)[0]
            classes = list(self._model.classes_)
            if True in classes:
                idx = classes.index(True)
            elif 1 in classes:
                idx = classes.index(1)
            else:
                idx = len(proba) - 1
            return float(proba[idx])
        except Exception:
            return None

    def train(self) -> dict[str, Any]:
        try:
            from sklearn.ensemble import RandomForestClassifier
        except ImportError:
            return {"ok": False, "error": "Install scikit-learn: pip install scikit-learn"}

        X: list[list[float]] = []
        y: list[bool] = []
        with db_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT domain, website_status, html_title, text_excerpt,
                       has_about_page, has_hiring_page, has_github_link,
                       COALESCE(ai_keyword_score, 0) AS ak,
                       COALESCE(content_quality_score, 0) AS cq,
                       ai_keywords_json, has_mx_valid_email, domain_age_days, human_label
                FROM domains
                WHERE human_label IN ('real', 'spam')
                """
            ).fetchall()

        import json

        for r in rows:
            label = r["human_label"]
            y.append(label == "real")
            ak_sig: dict[str, Any] = {}
            raw_j = r["ai_keywords_json"]
            if raw_j:
                try:
                    mentions = json.loads(raw_j)
                    if isinstance(mentions, dict):
                        ak_sig = {"keyword_diversity": len(mentions)}
                except json.JSONDecodeError:
                    pass
            row_dict = {
                "website_status": r["website_status"],
                "html_title": r["html_title"],
                "text_excerpt": r["text_excerpt"],
                "has_about_page": r["has_about_page"],
                "has_hiring_page": r["has_hiring_page"],
                "has_github_link": r["has_github_link"],
                "ai_keyword_score": r["ak"],
                "content_quality_score": r["cq"],
                "ai_signals": ak_sig,
                "has_mx_valid_email": r["has_mx_valid_email"],
                "domain_age_days": r["domain_age_days"],
            }
            X.append(_features(row_dict))

        if len(X) < _MIN_SAMPLES:
            return {
                "ok": False,
                "error": f"Need at least {_MIN_SAMPLES} labeled rows (real/spam); got {len(X)}",
            }
        if len(set(y)) < 2:
            return {"ok": False, "error": "Need both 'real' and 'spam' labels to train"}

        clf = RandomForestClassifier(n_estimators=80, max_depth=12, random_state=42)
        clf.fit(X, y)
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.model_path, "wb") as f:
            pickle.dump(clf, f)
        self._model = clf
        _predictors.pop(self.db_path, None)
        return {"ok": True, "samples": len(X), "path": str(self.model_path)}


_predictors: dict[str, MLPredictor] = {}


def get_predictor(db_path: str = DEFAULT_DB_PATH) -> MLPredictor:
    if db_path not in _predictors:
        _predictors[db_path] = MLPredictor(db_path)
    return _predictors[db_path]
