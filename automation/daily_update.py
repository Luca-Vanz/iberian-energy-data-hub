from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

import requests


REPO_ROOT = Path(__file__).resolve().parents[1]
DATABASE_PATH = REPO_ROOT / "data" / "database" / "iberian_energy.db"
PUBLIC_DATABASE_PATH = REPO_ROOT / "deployment" / "iberian_energy_public.db"
PUBLIC_GZIP_PATH = REPO_ROOT / "deployment" / "iberian_energy_public.db.gz"
STATE_PATH = REPO_ROOT / "data" / "logs" / "daily_update_state.json"
REPORT_PATH = REPO_ROOT / "data" / "logs" / "daily_update_report.json"
LOCK_PATH = REPO_ROOT / "data" / "logs" / "daily_update.lock"
MADRID = ZoneInfo("Europe/Madrid")


def run_command(label: str, *arguments: str, env: dict[str, str] | None = None) -> None:
    print()
    print("=" * 78)
    print(label)
    print("=" * 78)
    subprocess.run(list(arguments), cwd=REPO_ROOT, env=env, check=True)


def run_module(label: str, module: str, *arguments: str) -> None:
    run_command(label, sys.executable, "-m", module, *arguments)


@contextmanager
def update_lock() -> Iterator[None]:
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)

    try:
        handle = LOCK_PATH.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise RuntimeError(
            f"Another daily update appears to be running: {LOCK_PATH}"
        ) from exc

    try:
        handle.write(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": datetime.now(MADRID).isoformat(),
                }
            )
        )
        handle.flush()
        yield
    finally:
        handle.close()
        LOCK_PATH.unlink(missing_ok=True)


def require_preflight() -> None:
    required_paths = (
        DATABASE_PATH,
        REPO_ROOT / "data" / "raw" / "omie",
        REPO_ROOT / "data" / "raw" / "esios" / "balancing",
        REPO_ROOT / "data" / "raw" / "ren" / "balancing",
    )
    missing = [str(path) for path in required_paths if not path.exists()]

    if missing:
        raise RuntimeError(
            "The persistent runner is not seeded with the local database/raw "
            "archive. Missing: " + ", ".join(missing)
        )

    for name in ("ESIOS_API_KEY", "ENTSOE_API_TOKEN"):
        if not os.getenv(name, "").strip() and not (REPO_ROOT / ".env").exists():
            raise RuntimeError(f"{name} is not configured")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(8 * 1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def compress_public_database() -> None:
    temporary = PUBLIC_GZIP_PATH.with_suffix(".gz.part")
    temporary.unlink(missing_ok=True)

    with PUBLIC_DATABASE_PATH.open("rb") as source:
        with gzip.open(temporary, "wb", compresslevel=6) as target:
            for chunk in iter(lambda: source.read(8 * 1024 * 1024), b""):
                target.write(chunk)

    temporary.replace(PUBLIC_GZIP_PATH)


def wait_for_public_api(process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 90

    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("The public API stopped before becoming healthy")

        try:
            response = requests.get("http://127.0.0.1:8001/health", timeout=3)
            payload = response.json()

            if response.ok and payload.get("mode") == "public":
                return
        except (requests.RequestException, ValueError):
            pass

        time.sleep(2)

    raise RuntimeError("Timed out waiting for the public API health check")


def run_public_tests() -> None:
    environment = os.environ.copy()
    environment["IBERIAN_APP_MODE"] = "public"
    environment["PYTHONUTF8"] = "1"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "src.api.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8001",
        ],
        cwd=REPO_ROOT,
        env=environment,
    )

    try:
        wait_for_public_api(process)
        run_command(
            "Public-mode smoke tests",
            sys.executable,
            str(REPO_ROOT / "tests" / "smoke_test_public_mode.py"),
            env=environment,
        )
        run_command(
            "Fundamentals smoke tests",
            sys.executable,
            str(REPO_ROOT / "tests" / "smoke_test_fundamentals.py"),
            env=environment,
        )
    finally:
        process.terminate()

        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def available_release_tag(repository: str, token: str, now: datetime) -> str:
    base_tag = f"public-db-{now:%Y-%m-%d}"
    response = requests.get(
        f"https://api.github.com/repos/{repository}/releases/tags/{base_tag}",
        headers=github_headers(token),
        timeout=30,
    )

    if response.status_code == 404:
        return base_tag

    response.raise_for_status()
    return f"{base_tag}-r{now:%H%M%S}"


def publish_release(database_hash: str, now: datetime) -> tuple[str, str]:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repository = os.getenv(
        "GITHUB_REPOSITORY",
        "Luca-Vanz/iberian-energy-data-hub",
    ).strip()

    if not token:
        raise RuntimeError("GITHUB_TOKEN is required to publish the release")

    tag = available_release_tag(repository, token, now)
    release_response = requests.post(
        f"https://api.github.com/repos/{repository}/releases",
        headers=github_headers(token),
        json={
            "tag_name": tag,
            "target_commitish": "main",
            "name": f"Public database — {now:%d %B %Y}",
            "body": (
                "Validated automated public database snapshot. Production is "
                "not deployed automatically; review this release before updating "
                "Render.\n\n"
                f"SHA-256: `{database_hash}`"
            ),
            "draft": False,
            "prerelease": False,
        },
        timeout=60,
    )
    release_response.raise_for_status()
    release = release_response.json()

    with PUBLIC_GZIP_PATH.open("rb") as asset:
        upload_response = requests.post(
            f"https://uploads.github.com/repos/{repository}/releases/"
            f"{release['id']}/assets",
            headers={
                **github_headers(token),
                "Content-Type": "application/gzip",
                "Content-Length": str(PUBLIC_GZIP_PATH.stat().st_size),
            },
            params={"name": "iberian_energy_public.db.gz"},
            data=asset,
            timeout=900,
        )
    upload_response.raise_for_status()
    return release["html_url"], upload_response.json()["browser_download_url"]


def write_report(payload: dict[str, object]) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()

    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as summary:
            summary.write("## Iberian Energy Data Hub daily update\n\n")
            summary.write(f"- Status: **{payload['status']}**\n")
            summary.write(f"- Finished: {payload['finished_at']}\n")

            if payload.get("release_url"):
                summary.write(f"- Release: {payload['release_url']}\n")

            if payload.get("message"):
                summary.write(f"- Note: {payload['message']}\n")


def update_data(lookback_days: int) -> None:
    now = datetime.now(MADRID)
    today = now.date()
    start = today - timedelta(days=lookback_days)
    start_compact = start.strftime("%Y%m%d")
    end_compact = today.strftime("%Y%m%d")
    current_year = str(today.year)

    run_module(
        "OMIE day-ahead refresh",
        "src.run_omie_pipeline",
        start_compact,
        end_compact,
        "--force",
    )
    run_module(
        "OMIE intraday-auction download",
        "src.collectors.omie_intraday_auction",
        start_compact,
        end_compact,
        "--force",
    )
    run_module(
        "OMIE continuous-intraday download",
        "src.collectors.omie_intraday_continuous",
        end_compact,
    )
    run_module(
        "Spanish ESIOS balancing download",
        "src.collectors.esios_balancing_prices",
        "--end",
        end_compact,
        "--pause",
        "0.35",
    )
    run_module(
        "Portuguese REN balancing download",
        "src.collectors.ren_balancing_prices",
        "--end",
        end_compact,
    )
    run_module(
        "ENTSO-E fundamentals refresh",
        "src.collectors.entsoe_fundamentals",
        "--start-year",
        current_year,
        "--end-year",
        current_year,
    )
    run_module("Load OMIE intraday auctions", "src.database.load_omie_intraday_auctions")
    run_module("Load OMIE continuous intraday", "src.database.load_omie_intraday_continuous")
    run_module("Build unified wholesale prices", "src.database.build_market_price_data")
    run_module("Load Spanish ESIOS balancing prices", "src.database.load_esios_balancing_prices")
    run_module("Load Portuguese REN balancing prices", "src.database.load_ren_balancing_prices")
    run_module(
        "Build and validate sanitized public database",
        "src.database.build_public_database",
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Refresh, validate and publish the Iberian Energy Data Hub public database."
        )
    )
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--no-publish", action="store_true")
    parser.add_argument("--lookback-days", type=int, default=3)
    args = parser.parse_args()
    now = datetime.now(MADRID)

    if args.scheduled and now.hour != 6:
        print(f"Schedule guard: {now.isoformat()} is not 06:xx Europe/Madrid; skipping.")
        return 0

    if args.lookback_days < 1:
        parser.error("--lookback-days must be at least 1")

    report: dict[str, object] = {"status": "failed", "started_at": now.isoformat()}

    try:
        with update_lock():
            require_preflight()
            update_data(args.lookback_days)
            run_public_tests()
            compress_public_database()
            database_hash = sha256(PUBLIC_DATABASE_PATH)
            previous = {}

            if STATE_PATH.exists():
                previous = json.loads(STATE_PATH.read_text(encoding="utf-8"))

            if previous.get("database_sha256") == database_hash:
                report.update(
                    status="unchanged",
                    message="Validation passed; no new public database content.",
                )
            elif args.no_publish:
                report.update(
                    status="validated",
                    message="Publishing disabled by --no-publish.",
                    database_sha256=database_hash,
                )
            else:
                release_url, asset_url = publish_release(database_hash, now)
                report.update(
                    status="released",
                    release_url=release_url,
                    asset_url=asset_url,
                    database_sha256=database_hash,
                    message="Review the release, then deploy it to Render manually.",
                )
                STATE_PATH.write_text(
                    json.dumps(
                        {
                            "database_sha256": database_hash,
                            "release_url": release_url,
                            "updated_at": datetime.now(MADRID).isoformat(),
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )

        report["finished_at"] = datetime.now(MADRID).isoformat()
        write_report(report)
        print(json.dumps(report, indent=2))
        return 0

    except Exception as exc:
        report.update(
            status="failed",
            finished_at=datetime.now(MADRID).isoformat(),
            message=f"{type(exc).__name__}: {exc}",
        )
        write_report(report)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
