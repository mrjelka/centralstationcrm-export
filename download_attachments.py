#!/usr/bin/env python3
"""Download every attachment from a CentralStationCRM account.

Configuration is read from a `.env` file next to this script (override with
the CSC_ENV_FILE environment variable). Expected keys:
  CSC_API_KEY   (required) Your CentralStationCRM API key.
  CSC_BASE_URL  (required) Your account base URL,
                e.g. https://your-subdomain.centralstationcrm.net
  CSC_OUT_DIR   (optional) Output directory. Defaults to ./attachments
"""

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def load_env_file(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


_DEFAULT_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
ENV_FILE = os.environ.get("CSC_ENV_FILE", _DEFAULT_ENV_PATH)
_env = load_env_file(ENV_FILE)

API_KEY = _env.get("CSC_API_KEY")
BASE_URL = _env.get("CSC_BASE_URL", "").rstrip("/")
OUT_DIR = _env.get("CSC_OUT_DIR", "attachments")

PER_PAGE = 250
MAX_RETRIES = 5
RETRY_BACKOFF = 2.0  # seconds, doubled each retry


def die(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def api_get(path: str, params: dict | None = None) -> dict | list:
    url = f"{BASE_URL}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={
            "X-apikey": API_KEY,
            "Accept": "application/json",
            "User-Agent": "csc-attachment-downloader/1.0",
        },
    )
    delay = RETRY_BACKOFF
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 or 500 <= e.code < 600:
                if attempt == MAX_RETRIES:
                    raise
                print(
                    f"  http {e.code}, retrying in {delay:.0f}s "
                    f"(attempt {attempt}/{MAX_RETRIES})",
                    file=sys.stderr,
                )
                time.sleep(delay)
                delay *= 2
                continue
            body = e.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"HTTP {e.code} on {path}: {body}") from None
        except urllib.error.URLError as e:
            if attempt == MAX_RETRIES:
                raise
            print(f"  network error {e}, retrying in {delay:.0f}s", file=sys.stderr)
            time.sleep(delay)
            delay *= 2
    raise RuntimeError("unreachable")


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name: str) -> str:
    name = (name or "unnamed").strip().replace("/", "_").replace("\\", "_")
    name = _SAFE_NAME.sub("_", name).strip("._") or "unnamed"
    return name[:200]


def list_all_attachments() -> list[dict]:
    items: list[dict] = []
    page = 1
    while True:
        print(f"listing page {page}...")
        batch = api_get(
            "/api/attachments/", {"page": page, "perpage": PER_PAGE, "order": "id-asc"}
        )
        if not batch:
            break
        for entry in batch:
            att = entry.get("attachment", entry)
            items.append(att)
        if len(batch) < PER_PAGE:
            break
        page += 1
    return items


def download_one(att_id: str, out_path: str) -> bool:
    resp = api_get(f"/api/attachments/{att_id}")
    # att = resp.get("attachment", resp)
    # data_b64 = att.get("data")
    data_b64 = resp.get("data", resp)
    if not data_b64:
        print(f"  skip {att_id}: no data field returned", file=sys.stderr)
        return False
    try:
        blob = base64.b64decode(data_b64)
    except Exception as e:
        print(f"  skip {att_id}: base64 decode failed: {e}", file=sys.stderr)
        return False
    tmp = out_path + ".part"
    with open(tmp, "wb") as f:
        f.write(blob)
    os.replace(tmp, out_path)
    return True


def main() -> None:
    if not API_KEY:
        die(f"CSC_API_KEY is not set in {ENV_FILE}")
    if not BASE_URL:
        die(
            f"CSC_BASE_URL is not set in {ENV_FILE} "
            "(e.g. https://your-subdomain.centralstationcrm.net)"
        )

    os.makedirs(OUT_DIR, exist_ok=True)

    attachments = list_all_attachments()
    print(f"found {len(attachments)} attachments")

    ok = skipped = failed = 0
    for i, att in enumerate(attachments, 1):
        att_id = att.get("id")
        filename = safe_filename(att.get("filename") or f"{att_id}")
        # Prefix with id to guarantee uniqueness across the flat output dir.
        out_name = f"{att_id}__{filename}"
        out_path = os.path.join(OUT_DIR, out_name)

        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            skipped += 1
            continue

        print(f"[{i}/{len(attachments)}] {out_name}")
        try:
            if download_one(att_id, out_path):
                ok += 1
            else:
                failed += 1
        except Exception as e:
            print(f"  failed: {e}", file=sys.stderr)
            failed += 1

    print(
        f"\ndone. downloaded={ok} skipped={skipped} failed={failed} "
        f"out_dir={os.path.abspath(OUT_DIR)}"
    )
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
