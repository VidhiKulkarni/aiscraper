"""Email digest and optional Slack webhook for high-confidence domains."""

from __future__ import annotations

import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

import pandas as pd
import requests

from discovery.config import (
    ALERT_RECIPIENTS,
    DEFAULT_DB_PATH,
    SLACK_WEBHOOK_URL,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_SENDER,
    SMTP_USERNAME,
)
from discovery.database import db_session


class AlertManager:
    def __init__(
        self,
        smtp_config: dict[str, Any] | None = None,
        recipients: list[str] | None = None,
        db_path: str = DEFAULT_DB_PATH,
    ):
        self.db_path = db_path
        self.recipients = recipients if recipients is not None else ALERT_RECIPIENTS
        self.smtp_config = smtp_config or {
            "host": SMTP_HOST,
            "port": SMTP_PORT,
            "username": SMTP_USERNAME,
            "password": SMTP_PASSWORD,
            "sender": SMTP_SENDER,
        }

    def send_daily_digest(self, min_score: int = 75, hours: int = 24) -> bool:
        hours = max(1, min(int(hours), 24 * 30))
        with db_session(self.db_path) as conn:
            is_pg = conn.__class__.__module__.startswith("psycopg")
            created_filter = (
                f"created_at >= (NOW() - INTERVAL '{hours} hours')"
                if is_pg
                else f"datetime(created_at) >= datetime('now', '-{hours} hours')"
            )
            recent_high = pd.read_sql_query(
                f"""
                SELECT domain, html_title,
                       COALESCE(score_overall, score, 0) AS eff_score,
                       category, created_at
                FROM domains
                WHERE COALESCE(score_overall, score, 0) >= {("%s" if is_pg else "?")}
                AND {created_filter}
                ORDER BY eff_score DESC
                """,
                conn,
                params=(min_score,),
            )

        if recent_high.empty:
            return False

        html = self._build_email_html(recent_high.rename(columns={"eff_score": "score_overall"}))
        if self.smtp_config.get("host") and self.recipients:
            self._send_email(
                subject=f"{len(recent_high)} new high-signal AI domains",
                html_body=html,
            )
        if SLACK_WEBHOOK_URL:
            self._post_slack(recent_high)
        return True

    def _build_email_html(self, df: pd.DataFrame) -> str:
        rows = ""
        for _, row in df.iterrows():
            dom = row["domain"]
            title = row.get("html_title") or ""
            sc = row.get("score_overall") or row.get("eff_score") or 0
            rows += f"""
            <tr>
                <td><strong>{dom}</strong></td>
                <td>{title}</td>
                <td><strong>{sc}</strong></td>
                <td><a href="https://{dom}">Visit</a></td>
            </tr>
            """
        return f"""
        <html><body style="font-family: system-ui, sans-serif;">
        <h2>New AI domain signals</h2>
        <p>{len(df)} domains in the window:</p>
        <table style="width:100%; border-collapse:collapse;">
        <tr style="background:#f0f0f0;">
            <th style="border:1px solid #ddd;padding:8px;">Domain</th>
            <th style="border:1px solid #ddd;padding:8px;">Title</th>
            <th style="border:1px solid #ddd;padding:8px;">Score</th>
            <th style="border:1px solid #ddd;padding:8px;">Link</th>
        </tr>
        {rows}
        </table>
        </body></html>
        """

    def _send_email(self, subject: str, html_body: str) -> None:
        cfg = self.smtp_config
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = cfg["sender"]
        msg.attach(MIMEText(html_body, "html"))

        with smtplib.SMTP(cfg["host"], int(cfg["port"])) as server:
            server.starttls()
            if cfg.get("username"):
                server.login(cfg["username"], cfg["password"])
            for recipient in self.recipients:
                msg["To"] = recipient
                server.sendmail(cfg["sender"], recipient, msg.as_string())

    def _post_slack(self, df: pd.DataFrame) -> None:
        lines = [f"*{len(df)} high-signal domains*"]
        for _, row in df.head(20).iterrows():
            lines.append(f"• `{row['domain']}` — score {row.get('eff_score', row.get('score_overall', ''))}")
        try:
            requests.post(
                SLACK_WEBHOOK_URL,
                json={"text": "\n".join(lines)},
                timeout=15,
            )
        except requests.RequestException:
            pass
