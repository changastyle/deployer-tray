"""Cliente minimo de la API REST de GitHub."""
from pathlib import Path

import requests

from . import config

API = "https://api.github.com"


class GitHubClient:
    def __init__(self, token: str = config.TOKEN):
        self.s = requests.Session()
        self.s.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    def _get(self, path: str, **params):
        r = self.s.get(f"{API}{path}", params=params, timeout=30)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    # ---------- repos ----------

    def list_repos(self) -> list:
        repos, page = [], 1
        while True:
            batch = self._get("/user/repos", per_page=100, page=page,
                              sort="pushed", direction="desc")
            if not batch:
                break
            repos.extend(batch)
            page += 1
        return repos

    # ---------- releases ----------

    def latest_release(self, full_name: str) -> dict | None:
        return self._get(f"/repos/{full_name}/releases/latest")

    @staticmethod
    def pick_asset(release: dict) -> dict | None:
        """Prefiere .jar; si no, el primer asset."""
        assets = release.get("assets") or []
        for a in assets:
            if a["name"].lower().endswith(".jar"):
                return a
        return assets[0] if assets else None

    def download_asset(self, asset: dict, dest_dir: Path,
                       on_progress=None) -> Path:
        """Descarga un asset de release (funciona en repos privados via API url).
        on_progress(pct, detail) reporta % por Content-Length si existe."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / asset["name"]
        with self.s.get(asset["url"],
                        headers={"Accept": "application/octet-stream"},
                        stream=True, timeout=300) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(dest, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress and total:
                        on_progress(done * 100 // total,
                                    f"{done >> 20}/{total >> 20} MiB")
        if on_progress:
            on_progress(100, "listo")
        return dest

    def download_zipball(self, full_name: str, dest_dir: Path,
                         on_progress=None) -> Path:
        """Baja el zipball del repo y lo extrae en dest_dir/<full_name>/.
        Fallback cuando no hay `git` instalado (snapshot sin historial)."""
        import zipfile
        dest_dir.mkdir(parents=True, exist_ok=True)
        zpath = dest_dir / f"{full_name.replace('/', '_')}.zip"
        with self.s.get(f"{API}/repos/{full_name}/zipball",
                        stream=True, timeout=300) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(zpath, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress and total:
                        on_progress(done * 100 // total, "zipball")
        if on_progress:
            on_progress(95, "extrayendo")
        out = dest_dir / full_name.split("/")[-1]
        with zipfile.ZipFile(zpath) as z:
            z.extractall(out)
        zpath.unlink()
        return out

    # ---------- container packages (GHCR) ----------

    def list_container_packages(self) -> list:
        """Todos los packages 'container' del usuario (c/u con repo link si existe)."""
        try:
            pkgs, page = [], 1
            while True:
                batch = self._get("/user/packages",
                                  package_type="container",
                                  per_page=100, page=page) or []
                if not batch:
                    break
                pkgs.extend(batch)
                page += 1
            return pkgs
        except requests.HTTPError:
            return []

    def latest_package_tag(self, owner: str, pkg_name: str) -> str:
        """Primer tag de la version mas reciente del paquete; 'latest' de fallback."""
        try:
            versions = self._get(f"/user/packages/container/{pkg_name}/versions",
                                 per_page=1) or []
            tags = (versions[0].get("metadata", {})
                    .get("container", {}).get("tags") or []) if versions else []
            return tags[0] if tags else "latest"
        except requests.HTTPError:
            return "latest"
