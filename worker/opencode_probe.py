"""Run Apple Vision and OpenCode once for a selected Card Manager scan."""

import argparse
from getpass import getpass
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, build_opener
from uuid import UUID

from .opencode import DEFAULT_URL, OpenCode, metadata_fields, request
from .run import recognize_image


def scan_evidence(opener, server, scan_id, ocr):
    endpoint = f"{server}/scan/jobs/{scan_id}"
    scan = request(opener, endpoint)
    evidence = {}
    with TemporaryDirectory(prefix="card-manager-opencode-") as folder:
        for index, photo in enumerate(scan["photos"]):
            side = photo["side"]
            photo_id = UUID(photo["id"])
            image = Path(folder) / f"{index}.jpg"
            image.write_bytes(request(opener, f"{endpoint}/photos/{side}/{photo_id}", binary=True))
            key = side if side not in evidence else f"{side}:{photo_id}"
            evidence[key] = recognize_image(str(ocr), image)
    return evidence, scan.get("has_damage")


def run_opencode(opencode, evidence, has_damage):
    session = opencode.session()
    print(f"Сессия OpenCode: {session}", flush=True)
    metadata = opencode.metadata(session, evidence)
    print(f"\nbook-metadata\n{metadata}", flush=True)
    isbn = metadata_fields(metadata)["isbn"]
    if isbn is None:
        print("Поиск цен пропущен. В ответе book-metadata нет ISBN с корректной контрольной цифрой.")
        return
    pricing = opencode.pricing(session, isbn, has_damage)
    print(f"\nbook-pricing\n{pricing}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default=os.environ.get("CARD_MANAGER_SERVER"))
    parser.add_argument("--scan", type=UUID)
    parser.add_argument("--ocr", type=Path, default=Path(__file__).with_name("ocr"))
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--run-opencode", action="store_true", help="Run book-metadata and book-pricing after OCR.")
    parser.add_argument("--model", default="opencode/big-pickle")
    args = parser.parse_args()
    server = (args.server or "").rstrip("/")
    if urlsplit(server).scheme != "https" or not urlsplit(server).hostname:
        parser.error("Укажи HTTPS-адрес Card Manager в --server.")
    if not args.ocr.is_file():
        parser.error("Сначала скомпилируй worker/ocr.swift или укажи путь к OCR в --ocr.")
    if args.run_opencode and not all(args.model.partition("/")):
        parser.error("Укажи модель в формате provider/model.")

    server_client = build_opener(HTTPCookieProcessor(CookieJar()))
    try:
        request(server_client, f"{server}/auth/login", payload={
            "username": input("Логин Card Manager: "), "password": getpass("Пароль Card Manager: "),
        })
        scan_id = args.scan
        if scan_id is None:
            drafts = request(server_client, f"{server}/scan/jobs")
            for draft in drafts:
                print(draft["id"], draft["status"], f"снимков: {len(draft['photos'])}")
            scan_id = UUID(input("UUID тестовой съёмки: ").strip())
        evidence, has_damage = scan_evidence(server_client, server, scan_id, args.ocr)
        if not any(evidence.values()):
            raise ValueError("Apple Vision не нашла текста или штрихкодов на снимках.")
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
        if args.run_opencode and input(f"Передать этот текст модели {args.model}? [y/N] ").strip().lower() == "y":
            password = os.environ.get("OPENCODE_PASSWORD") or getpass("Пароль OpenCode: ")
            opencode = OpenCode(DEFAULT_URL, password, args.workspace.resolve(), args.model)
            run_opencode(opencode, evidence, has_damage)
    except (URLError, OSError, SubprocessError, ValueError, KeyError, TypeError, EOFError) as exc:
        parser.exit(1, f"Пробный прогон: {exc}\n")


if __name__ == "__main__":
    main()
