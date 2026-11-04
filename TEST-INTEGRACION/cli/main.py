import os
from datetime import datetime

import requests

TOKEN = os.environ.get("GH_TOKEN", "***REMOVED***")
API_URL = "https://api.github.com/user/repos"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


def get_all_repos() -> list[dict]:
    """Fetch every repo of the authenticated user, following pagination."""
    repos: list[dict] = []
    page = 1
    while True:
        resp = requests.get(
            API_URL,
            headers=HEADERS,
            params={"per_page": 100, "page": page, "sort": "pushed", "direction": "desc"},
            timeout=30,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        repos.extend(batch)
        page += 1
    return repos


def main() -> None:
    repos = get_all_repos()
    # Most recent activity first (fallback to updated_at when never pushed).
    repos.sort(key=lambda r: r.get("pushed_at") or r.get("updated_at") or "", reverse=True)

    print(f"\n{len(repos)} repositorios (mas reciente primero):\n")
    header = f'{"#":>3}  {"NOMBRE":<48} {"TIPO":<8} {"ULTIMO PUSH":<19} URL'
    print(header)
    print("-" * len(header))
    for i, r in enumerate(repos, 1):
        pushed = r.get("pushed_at") or r.get("updated_at") or ""
        fecha = datetime.fromisoformat(pushed.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M") if pushed else "-"
        tipo = "private" if r["private"] else "public"
        print(f"{i:>3}  {r['name']:<48} {tipo:<8} {fecha:<19} {r['html_url']}")


if __name__ == "__main__":
    main()
