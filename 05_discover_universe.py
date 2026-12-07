"""Discover current NASDAQ/NYSE/AMEX common-stock and ADR candidates.

No MySQL access. No price or financial-statement download. Outputs are
provisional candidates, exclusions, review queues, and raw evidence snapshots.
"""

import argparse
import csv
import getpass
import hashlib
import io
import json
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

RULE_VERSION = "three-exchange-discovery-v1"
DIRECTORIES = {
    "nasdaqlisted": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
    "otherlisted": "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
}
EXCHANGES = ("NASDAQ", "NYSE", "AMEX")
OTHER_EXCHANGES = {"N": "NYSE", "A": "AMEX"}
FIELDS = ["candidate_id", "official_symbol", "fmp_symbol", "exchange",
          "official_security_name", "fmp_company_name", "proposed_security_type",
          "decision", "reason", "official_source", "official_etf", "test_issue",
          "financial_status", "fmp_exchange", "fmp_is_etf", "fmp_is_fund",
          "fmp_is_active", "fmp_is_adr", "country", "sector", "industry",
          "legacy_reason", "symbol_match", "rule_version", "checked_at_utc"]


def utc():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def download(url, label):
    """Retry transient failures; never print a request URL containing a key."""
    for attempt in range(4):
        try:
            request = Request(url, headers={"User-Agent": "DSCI551-UniverseDiscovery/1.0"})
            with urlopen(request, timeout=60) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in {429, 500, 502, 503, 504} or attempt == 3:
                raise RuntimeError(f"{label}: HTTP {error.code}; no silent source fallback.") from None
            retry = error.headers.get("Retry-After", "")
            delay = min(60, max(2 ** (attempt + 1), int(retry) if retry.isdigit() else 0))
        except (URLError, TimeoutError, OSError):
            if attempt == 3:
                raise RuntimeError(f"{label}: network request failed.") from None
            delay = 2 ** (attempt + 1)
        print(f"[RETRY] {label}; waiting {delay}s")
        time.sleep(delay)


def parse_directory(data, kind):
    text = data.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text), delimiter="|")
    symbol_field = "Symbol" if kind == "nasdaqlisted" else "ACT Symbol"
    required = {symbol_field, "Security Name", "Test Issue", "ETF"}
    if kind == "otherlisted":
        required.add("Exchange")
    if not required.issubset(reader.fieldnames or []):
        raise ValueError(f"{kind}: unexpected headers; may be an HTML error page.")
    footer = ""
    records, seen = [], set()
    ignored = Counter()
    for raw in reader:
        symbol = (raw.get(symbol_field) or "").strip()
        if symbol.startswith("File Creation Time:"):
            footer = symbol
            continue
        if not symbol:
            continue
        exchange = "NASDAQ" if kind == "nasdaqlisted" else OTHER_EXCHANGES.get(raw.get("Exchange"))
        if exchange is None:
            ignored[raw.get("Exchange", "unknown")] += 1
            continue
        key = (exchange, symbol)
        if key in seen:
            raise ValueError(f"{kind}: duplicate listing key {key}.")
        seen.add(key)
        aliases = {symbol}
        for field in ["CQS Symbol", "NASDAQ Symbol"]:
            if raw.get(field):
                aliases.add(raw[field].strip())
        records.append({"id": exchange + ":" + symbol, "symbol": symbol,
                        "name": (raw.get("Security Name") or "").strip(),
                        "exchange": exchange, "aliases": aliases, "source": kind + ".txt",
                        "etf": raw.get("ETF", ""), "test": raw.get("Test Issue", ""),
                        "nextshares": raw.get("NextShares", ""),
                        "financial_status": raw.get("Financial Status", "")})
    if not records or not footer:
        raise ValueError(f"{kind}: empty result or missing creation-time footer.")
    return records, {"file_creation_time": footer, "target_listing_rows": len(records),
                     "ignored_other_exchange_codes": dict(ignored)}


def fetch_screener(exchange, key, raw_dir, limit, pause):
    """Read to an empty page; detect pagination that repeats or stops advancing."""
    all_rows = []
    seen_symbols = set()
    pages = []
    for page in range(200):
        params = {"exchange": exchange, "isActivelyTrading": "true",
                  "includeAllShareClasses": "true", "limit": limit, "page": page}
        url = "https://financialmodelingprep.com/stable/company-screener?" + urlencode({**params, "apikey": key})
        data = download(url, f"FMP {exchange} page {page}")
        try:
            rows = json.loads(data)
        except ValueError:
            raise ValueError(f"FMP {exchange}: invalid JSON response.") from None
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not row.get("symbol") for row in rows):
            raise ValueError(f"FMP {exchange}: unexpected response; check plan/permissions.")
        filename = f"fmp_{exchange}_page_{page:03d}.json"
        response_file = f"fmp_{exchange}_page_{page:03d}.response.json"
        (raw_dir / response_file).write_bytes(data)
        write_json(raw_dir / filename, {"endpoint": "company-screener", "parameters": params,
                   "fetched_at_utc": utc(), "data": rows})
        pages.append({"file": filename, "response_file": response_file,
                      "rows": len(rows), "response_sha256": digest(data)})
        print(f"[FMP] {exchange} page={page}, rows={len(rows)}")
        if not rows:
            if page == 0:
                raise ValueError(f"FMP {exchange}: first page is empty; coverage cannot be confirmed.")
            return all_rows, pages
        symbols = {str(row["symbol"]).strip() for row in rows}
        if page and not symbols - seen_symbols:
            raise ValueError(f"FMP {exchange}: pagination stopped advancing; refusing a truncated universe.")
        seen_symbols.update(symbols)
        all_rows.extend(rows)
        time.sleep(pause)
    raise ValueError("FMP pagination exceeded the safety limit; review before continuing.")


def load_legacy(path):
    if not path.is_file():
        raise ValueError(f"Historical review file not found: {path}")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not {"ticker", "reason"}.issubset(reader.fieldnames or []):
            raise ValueError("Historical file requires ticker and reason columns.")
        result = {}
        for row in reader:
            symbol = row["ticker"].strip()
            if not symbol or symbol in result:
                raise ValueError("Historical file has blank or duplicate tickers.")
            result[symbol] = row["reason"]
    return result


def normalize_exchange(row):
    value = str(row.get("exchangeShortName") or row.get("exchange") or "").strip().upper()
    aliases = {"NASDAQ": "NASDAQ", "NASDAQ GLOBAL SELECT": "NASDAQ",
               "NASDAQ GLOBAL MARKET": "NASDAQ", "NASDAQ CAPITAL MARKET": "NASDAQ",
               "NYSE": "NYSE", "NEW YORK STOCK EXCHANGE": "NYSE",
               "AMEX": "AMEX", "NYSE AMERICAN": "AMEX", "NYSE MKT": "AMEX"}
    return aliases.get(value, value)


def instrument_type(name, nasdaq=False):
    # Nasdaq names often separate the issuer from the instrument with ' - '.
    description = name.rsplit(" - ", 1)[-1] if nasdaq and " - " in name else name
    negative = [
        ("preferred", r"\bpreferred\s+(?:stock|shares?|securities)\b|\bpreference\s+shares?\b"),
        ("bond_or_note", r"\b(?:senior|subordinated|junior|unsecured|secured|convertible)\s+(?:\w+\s+){0,3}(?:notes?|debentures?|bonds?)\b|\b(?:notes?|bonds?|debentures?)\s+due\b"),
        ("warrant", r"\bwarrants?\b"),
        ("right", r"\brights?\s+(?:to|each|expiring)\b|^rights?$"),
        ("unit", r"\bunits\b|\bunit\s*(?:,|$)|\bequity\s+unit\b"),
        ("fund", r"\bclosed[- ]end\s+fund\b|\bexchange[- ]traded\s+(?:fund|note)\b|\bETF\b|\bETN\b"),
    ]
    for label, pattern in negative:
        if re.search(pattern, description, re.I):
            return label
    if re.search(r"\bAmerican\s+Deposit[ao]ry\s+(?:Shares?|Receipts?)\b|\bADRs?\b|\bADSs?\b", description, re.I):
        return "adr"
    if re.search(r"\b(?:common|ordinary)\s+(?:stock|shares?)\b", description, re.I):
        return "common_stock"
    return "unknown"


def make_candidates(official, fmp_rows, legacy):
    aliases = defaultdict(set)
    by_id = {r["id"]: r for r in official}
    for r in official:
        for symbol in r["aliases"]:
            aliases[symbol].add(r["id"])
    # Multiple screener queries can return the same cross-listed security.
    fmp = defaultdict(dict)
    for row in fmp_rows:
        symbol = str(row["symbol"]).strip()
        fmp[symbol][json.dumps(row, sort_keys=True)] = row
    linked = defaultdict(list)
    unmatched = []
    for symbol, variants in sorted(fmp.items()):
        matches = aliases.get(symbol, set())
        if len(matches) == 1:
            linked[next(iter(matches))].append((symbol, list(variants.values())))
        else:
            unmatched.append((symbol, list(variants.values()), "ambiguous_official_symbol" if matches else "not_matched_to_official_directory"))

    result = []
    checked = utc()
    for identity, listing in sorted(by_id.items()):
        links = linked[identity]
        row = links[0][1][0] if len(links) == 1 and len(links[0][1]) == 1 else {}
        symbol = links[0][0] if len(links) == 1 else ""
        history = " | ".join(sorted({legacy[s] for s in listing["aliases"] | {symbol} if s in legacy}))
        proposed = instrument_type(listing["name"], listing["exchange"] == "NASDAQ")
        base = {"candidate_id": identity, "official_symbol": listing["symbol"],
                "fmp_symbol": symbol, "exchange": listing["exchange"],
                "official_security_name": listing["name"], "fmp_company_name": row.get("companyName", ""),
                "proposed_security_type": proposed, "official_source": listing["source"],
                "official_etf": listing["etf"], "test_issue": listing["test"],
                "financial_status": listing["financial_status"], "fmp_exchange": normalize_exchange(row),
                "fmp_is_etf": row.get("isEtf", ""), "fmp_is_fund": row.get("isFund", ""),
                "fmp_is_active": row.get("isActivelyTrading", ""), "fmp_is_adr": row.get("isAdr", ""),
                "country": row.get("country", ""), "sector": row.get("sector", ""),
                "industry": row.get("industry", ""), "legacy_reason": history,
                "symbol_match": "exact_directory_alias" if row else "missing_or_ambiguous",
                "rule_version": RULE_VERSION, "checked_at_utc": checked}
        review = []
        if listing["test"] == "Y":
            decision, reason = "excluded", "official_test_issue"
        elif listing["etf"] == "Y" or listing["nextshares"] == "Y":
            decision, reason = "excluded", "official_etf_or_nextshares"
        elif proposed not in {"common_stock", "adr", "unknown"}:
            decision, reason = "excluded", "official_instrument_description:" + proposed
        else:
            if listing["test"] != "N" or listing["etf"] != "N":
                review.append("unknown_official_flags")
            if not row:
                review.append("FMP_missing_or_ambiguous")
            else:
                if normalize_exchange(row) != listing["exchange"]:
                    review.append("exchange_conflict")
                for flag in ["isEtf", "isFund"]:
                    if row.get(flag) is not False:
                        review.append("FMP_" + flag + "_true_or_unknown")
                if row.get("isActivelyTrading") is not True:
                    review.append("FMP_active_false_or_unknown")
                if isinstance(row.get("isAdr"), bool) and proposed in {"common_stock", "adr"}:
                    if row["isAdr"] != (proposed == "adr"):
                        review.append("ADR_flag_conflict")
                # A provider name can itself be corrupted, so it is review evidence only.
                provider_type = instrument_type(str(row.get("companyName", "")))
                if provider_type not in {"common_stock", "adr", "unknown"}:
                    review.append("provider_name_instrument_warning:" + provider_type)
            if history:
                review.append("historical_exclusion_requires_revalidation")
            if re.search(r"\bfunds?\b", listing["name"], re.I):
                review.append("fund_name_requires_instrument_review")
            if proposed == "unknown":
                review.append("no_positive_common_or_ADR_description")
            decision = "needs_review" if review else "included_candidate"
            reason = ";".join(review) if review else "directory_equity_description_and_consistent_FMP_flags;profile_pending"
        base.update(decision=decision, reason=reason)
        result.append(base)
    for symbol, variants, reason in unmatched:
        row = variants[0]
        # Do not automatically replace punctuation: class shares and preferred series may collide.
        suggestions = sorted({candidate for alias, ids in aliases.items()
                              if alias.replace(".", "-") == symbol.replace(".", "-")
                              for candidate in ids})
        result.append({"candidate_id": "FMP:" + symbol, "fmp_symbol": symbol,
            "exchange": normalize_exchange(row), "fmp_exchange": normalize_exchange(row),
            "fmp_company_name": row.get("companyName", ""), "proposed_security_type": "unknown",
            "decision": "needs_review", "reason": reason + (";possible_aliases=" + ",".join(suggestions) if suggestions else ""),
            "fmp_is_etf": row.get("isEtf", ""), "fmp_is_fund": row.get("isFund", ""),
            "fmp_is_active": row.get("isActivelyTrading", ""), "fmp_is_adr": row.get("isAdr", ""),
            "legacy_reason": legacy.get(symbol, ""), "symbol_match": "unresolved",
            "country": row.get("country", ""), "sector": row.get("sector", ""),
            "industry": row.get("industry", ""), "rule_version": RULE_VERSION, "checked_at_utc": checked})
    return result


def write_csv(path, rows):
    # csv preserves ticker strings such as NA; no pandas missing-value conversion.
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)


def main():
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exclude-file", type=Path, default=root / "manual_exclude_tickers.csv")
    parser.add_argument("--output-root", type=Path, default=root / "data" / "universe")
    parser.add_argument("--offline-run", type=Path, help="Reclassify a completed run using its saved sources, without network access")
    parser.add_argument("--page-size", type=int, default=1000)
    parser.add_argument("--request-interval", type=float, default=1.0)
    args = parser.parse_args()
    manifest = {"status": "running", "rule_version": RULE_VERSION, "started_at_utc": utc(),
                "scope": list(EXCHANGES), "classification": "provisional; company profiles and review pending",
                "database_writes": False, "sources": {}, "survivorship_bias": True}
    output = None
    try:
        if not 1 <= args.page_size <= 10000 or args.request_interval < 0:
            raise ValueError("Invalid page size or request interval.")
        legacy = load_legacy(args.exclude_file)
        output = args.output_root / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output.mkdir(parents=True, exist_ok=False)
        raw_dir = output / "raw"
        raw_dir.mkdir()
        shutil.copyfile(args.exclude_file, output / "historical_review_snapshot.csv")
        manifest["historical_review_rows"] = len(legacy)
        manifest["historical_review_sha256"] = digest(args.exclude_file.read_bytes())
        write_json(output / "summary.json", manifest)
        official = []
        fmp_rows = []
        if args.offline_run:
            previous = json.loads((args.offline_run / "summary.json").read_text(encoding="utf-8"))
            if previous.get("status") != "completed":
                raise ValueError("Offline reclassification requires a completed source run.")
            for kind in DIRECTORIES:
                data = (args.offline_run / "raw" / (kind + ".txt")).read_bytes()
                (raw_dir / (kind + ".txt")).write_bytes(data)
                records, metadata = parse_directory(data, kind)
                official.extend(records)
                manifest["sources"][kind] = {**metadata, "url": DIRECTORIES[kind], "sha256": digest(data)}
            for exchange in EXCHANGES:
                pages = previous["sources"]["fmp"][exchange]
                for page in pages:
                    source = args.offline_run / "raw" / page["file"]
                    payload = json.loads(source.read_text(encoding="utf-8"))
                    fmp_rows.extend(payload["data"])
                    shutil.copyfile(source, raw_dir / page["file"])
                    if page.get("response_file"):
                        raw_response = args.offline_run / "raw" / page["response_file"]
                        if digest(raw_response.read_bytes()) != page["response_sha256"]:
                            raise ValueError("Saved FMP response hash mismatch.")
                        shutil.copyfile(raw_response, raw_dir / page["response_file"])
            manifest["sources"]["fmp"] = previous["sources"]["fmp"]
            manifest["offline_source_run"] = str(args.offline_run.resolve())
        else:
            for kind, url in DIRECTORIES.items():
                data = download(url, kind)
                (raw_dir / (kind + ".txt")).write_bytes(data)
                records, metadata = parse_directory(data, kind)
                official.extend(records)
                manifest["sources"][kind] = {**metadata, "url": url, "fetched_at_utc": utc(), "sha256": digest(data)}
                print(f"[DIRECTORY] {kind}: {len(records)} listings on target exchanges")
            write_json(output / "summary.json", manifest)
            key = getpass.getpass("FMP API Key (hidden): ").strip()
            if not key:
                raise ValueError("FMP API key is empty.")
            manifest["sources"]["fmp"] = {}
            for exchange in EXCHANGES:
                rows, pages = fetch_screener(exchange, key, raw_dir, args.page_size, args.request_interval)
                fmp_rows.extend(rows)
                manifest["sources"]["fmp"][exchange] = pages
                write_json(output / "summary.json", manifest)
        records = make_candidates(official, fmp_rows, legacy)
        write_csv(output / "all_candidates.csv", records)
        for decision, filename in [("included_candidate", "included_candidates.csv"),
                                   ("excluded", "excluded.csv"), ("needs_review", "needs_review.csv")]:
            write_csv(output / filename, [r for r in records if r["decision"] == decision])
        manifest.update(status="completed", completed_at_utc=utc(),
            official_listing_rows=len(official), fmp_response_rows=len(fmp_rows),
            fmp_unique_symbols=len({r["symbol"] for r in fmp_rows}),
            decisions=dict(Counter(r["decision"] for r in records)),
            included_candidate_exchanges=dict(Counter(r["exchange"] for r in records if r["decision"] == "included_candidate")),
            included_candidate_types=dict(Counter(r["proposed_security_type"] for r in records if r["decision"] == "included_candidate")))
        write_json(output / "summary.json", manifest)
        print("\n[COMPLETED]", output)
        print(json.dumps(manifest["decisions"], indent=2))
        print("Candidate classification is provisional. No company profiles were fetched.")
        print("Next: enrich profiles, resolve discrepancies, approve the universe, then load MySQL.")
        print("Upload summary.json and the three decision CSVs for review.")
        return 0
    except (Exception, KeyboardInterrupt) as error:
        manifest.update(status="failed", completed_at_utc=utc(), error=f"{type(error).__name__}: {error}")
        if output is not None:
            write_json(output / "summary.json", manifest)
        print(f"[FAILED] {type(error).__name__}: {error}")
        print("No database was changed. Do not treat a failed run as a complete universe.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
