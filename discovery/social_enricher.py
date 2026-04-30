"""Twitter/X (optional), Product Hunt heuristic, social link extraction."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

from discovery.config import PRODUCT_HUNT_TOKEN, TWITTER_BEARER_TOKEN


class SocialEnricher:
    def __init__(self, twitter_bearer_token: str | None = None):
        self.twitter_token = (twitter_bearer_token or TWITTER_BEARER_TOKEN or "").strip()
        self.twitter_headers = (
            {"Authorization": f"Bearer {self.twitter_token}"} if self.twitter_token else {}
        )

    def search_twitter_account(self, company_name: str, domain: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "found": False,
            "handle": None,
            "followers": 0,
            "tweets_count": 0,
            "recent_activity": None,
            "verified": False,
        }
        if not self.twitter_token:
            return result

        slug = domain.lower().replace(".ai", "").replace(".", "")
        candidates = list(
            dict.fromkeys(
                [
                    slug,
                    re.sub(r"[^a-z0-9_]", "", company_name.lower().replace(" ", ""))[:15],
                ]
            )
        )
        for term in candidates:
            if not term or len(term) < 2:
                continue
            url = f"https://api.twitter.com/2/users/by/username/{term}"
            try:
                resp = requests.get(url, headers=self.twitter_headers, timeout=10)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                user = payload.get("data")
                if not user:
                    continue
                uid = user.get("id")
                metrics = user.get("public_metrics") or {}
                result["found"] = True
                result["handle"] = user.get("username")
                result["followers"] = int(metrics.get("followers_count") or 0)
                result["tweets_count"] = int(metrics.get("tweet_count") or 0)
                result["verified"] = bool(user.get("verified"))
                if uid:
                    result["recent_activity"] = self._get_recent_tweets(str(uid))
                break
            except (requests.RequestException, ValueError, KeyError, TypeError):
                continue

        return result

    def _get_recent_tweets(self, user_id: str, limit: int = 5) -> list[dict[str, Any]]:
        try:
            url = f"https://api.twitter.com/2/users/{user_id}/tweets"
            params = {
                "max_results": min(limit, 5),
                "tweet.fields": "created_at,public_metrics",
            }
            resp = requests.get(url, headers=self.twitter_headers, params=params, timeout=10)
            if resp.status_code != 200:
                return []
            tweets = resp.json().get("data") or []
            out = []
            for t in tweets:
                pm = t.get("public_metrics") or {}
                out.append(
                    {
                        "text": (t.get("text") or "")[:200],
                        "created_at": t.get("created_at"),
                        "likes": pm.get("like_count", 0),
                    }
                )
            return out
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return []

    def search_product_hunt(self, company_name: str, domain: str = "") -> dict[str, Any]:
        return self.check_product_hunt(company_name, domain)

    def check_product_hunt(self, company_name: str, domain: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "found": False,
            "on_product_hunt": False,
            "launch_status": None,
            "votes": 0,
            "url": None,
        }
        dom = (domain or "").lower().strip()
        brand = (company_name or "").strip()
        token = (PRODUCT_HUNT_TOKEN or "").strip()

        if token:
            try:
                gql = """
                query RecentPosts {
                  posts(first: 25, order: RANKING) {
                    edges {
                      node {
                        name
                        votesCount
                        url
                        website
                      }
                    }
                  }
                }
                """
                resp = requests.post(
                    "https://api.producthunt.com/v2/api/graphql",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json={"query": gql},
                    timeout=15,
                )
                if resp.status_code == 200:
                    payload = resp.json()
                    edges = (
                        payload.get("data", {})
                        .get("posts", {})
                        .get("edges", [])
                    )
                    host = dom.split(".")[0] if dom else ""
                    for edge in edges:
                        node = edge.get("node") or {}
                        web = (node.get("website") or "").lower()
                        name = (node.get("name") or "").lower()
                        if dom and dom in web:
                            result["found"] = True
                            result["on_product_hunt"] = True
                            result["votes"] = int(node.get("votesCount") or 0)
                            result["url"] = node.get("url")
                            result["launch_status"] = "launched"
                            break
                        if host and len(host) > 2 and host in web:
                            result["found"] = True
                            result["on_product_hunt"] = True
                            result["votes"] = int(node.get("votesCount") or 0)
                            result["url"] = node.get("url")
                            result["launch_status"] = "launched"
                            break
                        if brand and brand.lower() in name and len(brand) > 2:
                            result["found"] = True
                            result["on_product_hunt"] = True
                            result["votes"] = int(node.get("votesCount") or 0)
                            result["url"] = node.get("url")
                            result["launch_status"] = "launched"
                            break
            except (requests.RequestException, ValueError, KeyError, TypeError):
                pass

        if not result["found"] and brand:
            try:
                q = quote_plus(brand)
                url = f"https://www.producthunt.com/search?q={q}"
                resp = requests.get(
                    url,
                    timeout=10,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; DiscoveryBot/1.0)"},
                )
                if resp.status_code == 200:
                    text = resp.text.lower()
                    if dom and dom in text:
                        result["found"] = True
                        result["on_product_hunt"] = True
                        result["url"] = url
                    elif brand.lower() in text:
                        result["found"] = True
                        result["url"] = url
            except requests.RequestException:
                pass
        return result

    @staticmethod
    def extract_social_links_from_page(html_content: str) -> dict[str, str | None]:
        soup = BeautifulSoup(html_content, "html.parser")
        socials: dict[str, str | None] = {
            "twitter": None,
            "linkedin": None,
            "github": None,
            "youtube": None,
            "instagram": None,
        }
        for a in soup.find_all("a", href=True):
            link = a["href"].strip()
            low = link.lower()
            if "twitter.com" in low or "x.com/" in low:
                socials["twitter"] = socials["twitter"] or link
            elif "linkedin.com" in low:
                socials["linkedin"] = socials["linkedin"] or link
            elif "github.com" in low:
                socials["github"] = socials["github"] or link
            elif "youtube.com" in low or "youtu.be" in low:
                socials["youtube"] = socials["youtube"] or link
            elif "instagram.com" in low:
                socials["instagram"] = socials["instagram"] or link
        return socials
