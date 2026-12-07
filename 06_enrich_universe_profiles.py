"""Reconcile the supplied universe snapshot and optionally fetch FMP profiles.

No database writes. Default: offline reconciliation only.
Use --fetch-profiles --queue exceptions for the first profile collection pass.
"""

import argparse
import csv
import getpass
import hashlib
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

VERSION = "universe-reconciliation-v2"
BASE = Path(__file__).resolve().parent


def utc():
    return datetime.now(timezone.utc).isoformat()


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, rows, fields=None):
    fields = fields or list(dict.fromkeys(k for row in rows for k in row)) or ["status"]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def enhanced_type(row):
    name = row["official_security_name"]
    text = name.rsplit(" - ", 1)[-1] if row["exchange"] == "NASDAQ" and " - " in name else name
    # These rules are proposals based on the security description, not issuer-name guesses.
    if re.search(r"\bpreferred\s+(?:stock|shares?|securities)\b|\bpreference\s+shares?\b|^Preferred Class\b", text, re.I):
        # 'Preferred and Income Fund' is a fund name, not a preferred-share title.
        return "preferred"
    if re.search(r"\b(?:mortgage|senior|subordinated|unsecured|secured|convertible)\s+(?:\w+[ ,.-]*){0,4}\b(?:bonds?|notes?|debentures?)\b|\b(?:bonds?|notes?|debentures?)\s*[, ]+.*\bdue\b", text, re.I):
        return "bond_or_note"
    if re.search(r"\b(?:CorTS|STRATS|PPlus|ZONES|PARRS)\b|\bSynthetic Fixed.Income\b|\bCorporate Backed Tr(?:ust)? Cert", text, re.I):
        return "structured_product"
    if re.search(r"\bunits\b|\bunit\s*(?:[.,]|$)|\bbeneficial unit certificates\b", text, re.I):
        return "unit"
    if re.search(r"\bwarrants?\b", text, re.I):
        return "warrant"
    if re.search(r"\b(?:contingent value rights|share rights)\b|\bright\s*$", text, re.I):
        return "right"
    if row["proposed_security_type"] in {"common_stock", "adr"}:
        return row["proposed_security_type"]
    if re.search(r"\b(?:capital stock|(?:common |class [A-Z] )?subordinate voting shares|limited voting shares|ord\.? shares?)\b", text, re.I):
        return "common_stock"
    if re.search(r"\b(?:New York|NY) Registry Shares\b|\bRegistered Shares\b", text, re.I):
        return "registered_equity_review"
    if re.search(r"\bdeposit[ao]ry shares\b", text, re.I):
        return "depositary_underlying_review"
    return "unknown"


def suggested_symbols(symbol):
    proposals = set()
    if re.fullmatch(r".+-P[A-Z]", symbol):
        proposals.add(re.sub(r"-P([A-Z])$", r"$\1", symbol))
    if symbol.endswith("-UN"):
        proposals.add(symbol[:-3] + ".U")
    if symbol.endswith("-WT"):
        proposals.add(symbol[:-3] + ".W")
    if re.fullmatch(r".+-[A-Z]", symbol):
        proposals.add(symbol[:-2] + "." + symbol[-1])
    return proposals


def reconcile(input_dir):
    summary = json.loads((input_dir / "summary.json").read_text(encoding="utf-8"))
    if summary.get("status") != "completed":
        raise ValueError("Input discovery run is not completed.")
    groups = {name: read_csv(input_dir / (name + ".csv"))
              for name in ["included_candidates", "excluded", "needs_review"]}
    rows = sum(groups.values(), [])
    if len(rows) != len({r["candidate_id"] for r in rows}):
        raise ValueError("Duplicate candidate IDs across input files.")
    expected = summary["decisions"]
    for name, decision in [("included_candidates", "included_candidate"),
                           ("excluded", "excluded"), ("needs_review", "needs_review")]:
        if len(groups[name]) != expected[decision]:
            raise ValueError("Input file counts do not match the summary.")
    official = {r["candidate_id"]: dict(r) for r in rows if not r["candidate_id"].startswith("FMP:")}
    extras = [dict(r) for r in rows if r["candidate_id"].startswith("FMP:")]
    mapping = []
    attached = defaultdict(list)
    extra_actions = {}
    for row in extras:
        key = row["candidate_id"]
        if row["fmp_is_etf"] == "True" or row["fmp_is_fund"] == "True":
            extra_actions[key] = ("proposed_exclusion", "FMP_fund_or_ETF_flag;no_target_directory_match")
            continue
        matches = [official[row["exchange"] + ":" + symbol] for symbol in suggested_symbols(row["fmp_symbol"])
                   if row["exchange"] + ":" + symbol in official]
        if len(matches) == 1:
            target = matches[0]
            attached[target["candidate_id"]].append(row)
            extra_actions[key] = ("linked_to_directory", "proposed_symbol_mapping;identity_not_yet_verified")
            mapping.append({"fmp_symbol": row["fmp_symbol"], "official_symbol": target["official_symbol"],
                "exchange": row["exchange"], "target_candidate_id": target["candidate_id"],
                "official_security_name": target["official_security_name"],
                "fmp_company_name": row["fmp_company_name"],
                "target_v1_decision": target["decision"], "target_v2_type": enhanced_type(target),
                "mapping_status": "proposed;profile_and_identity_checks_pending"})
        else:
            extra_actions[key] = ("review", "unresolved_nonfund_FMP_only;listing_or_symbol_check_required")

    audit, queue = [], []
    for identity, row in sorted(official.items()):
        kind = enhanced_type(row)
        original_symbol = row["fmp_symbol"]
        links = attached[identity]
        conflict = len(links) > 1 or bool(original_symbol and links)
        if len(links) == 1 and not original_symbol:
            for field in ["fmp_symbol", "fmp_company_name", "fmp_exchange", "fmp_is_etf", "fmp_is_fund",
                          "fmp_is_active", "fmp_is_adr", "country", "sector", "industry"]:
                row[field] = links[0].get(field, "")
        flags_ok = (row["fmp_is_etf"] == "False" and row["fmp_is_fund"] == "False"
                    and row["fmp_is_active"] == "True" and row["fmp_exchange"] == row["exchange"])
        negative = kind in {"preferred", "bond_or_note", "structured_product", "unit", "warrant", "right"}
        if row["decision"] == "excluded":
            action, why = "proposed_exclusion", "retained_v1_exclusion:" + row["reason"]
        elif negative:
            action, why = "proposed_exclusion", "expanded_security_description:" + kind
        elif row["fmp_is_fund"] == "True" and re.search(r"\bfunds?\b", row["official_security_name"], re.I):
            action, why = "proposed_exclusion", "FMP_fund_flag_and_directory_fund_name;fund_scope_policy"
        elif row["decision"] == "included_candidate":
            action, why = "baseline_candidate", "v1_consistent_candidate;profile_pending"
        else:
            action, why = "review", "profile_or_documentary_evidence_required"
            if kind == "common_stock" and flags_ok and not conflict:
                action, why = "candidate_pending_profile", "equity_description_or_current_listing_evidence;identity_pending"
        if conflict:
            action, why = "review", "multiple_provider_symbols_for_one_directory_listing"
        fields = {**row, "v2_type": kind, "v2_action": action, "v2_reason": why,
                  "v2_rule_version": VERSION}
        audit.append(fields)
        if action != "proposed_exclusion":
            # A directory ticker absent from FMP is still worth a targeted profile request.
            symbol = row["fmp_symbol"] or row["official_symbol"]
            if symbol:
                queue.append({"candidate_id": identity, "symbol": symbol, "official_symbol": row["official_symbol"],
                    "exchange": row["exchange"], "official_security_name": row["official_security_name"],
                    "v2_type": kind, "priority": "baseline" if action == "baseline_candidate" else "exception",
                    "mapping_pending": str(bool(links)), "legacy_reason": row["legacy_reason"],
                    "decision_pending": why})
    for row in extras:
        action, why = extra_actions[row["candidate_id"]]
        audit.append({**row, "v2_type": "unknown", "v2_action": action,
                      "v2_reason": why, "v2_rule_version": VERSION})
        if action == "review":
            queue.append({"candidate_id": row["candidate_id"], "symbol": row["fmp_symbol"],
                "official_symbol": "", "exchange": row["exchange"], "official_security_name": "",
                "v2_type": "unknown", "priority": "exception", "mapping_pending": "False",
                "legacy_reason": row["legacy_reason"], "decision_pending": why})
    return summary, audit, mapping, queue


def fetch_profile(symbol, key):
    url = "https://financialmodelingprep.com/stable/profile?" + urlencode({"symbol": symbol, "apikey": key})
    for attempt in range(4):
        try:
            with urlopen(Request(url, headers={"User-Agent": "DSCI551-ProfileEnrichment/2"}), timeout=45) as response:
                data = json.load(response)
            if not isinstance(data, list):
                raise ValueError("Unexpected profile response shape.")
            payload = {"symbol_requested": symbol, "endpoint": "profile", "fetched_at_utc": utc(), "data": data}
            if len(data) != 1:
                payload["error"] = "profile_empty_or_ambiguous"
            return payload
        except HTTPError as error:
            if error.code in {401, 402, 403}:
                raise PermissionError(f"FMP HTTP {error.code}; check API key/plan.") from None
            if error.code not in {429, 500, 502, 503, 504} or attempt == 3:
                return {"symbol_requested": symbol, "error": f"HTTP {error.code}", "fetched_at_utc": utc()}
            retry_after = error.headers.get("Retry-After", "")
            wait = max(2 ** (attempt + 1), min(60, int(retry_after)) if retry_after.isdigit() else 0)
            time.sleep(wait)
        except (URLError, TimeoutError, OSError):
            if attempt == 3:
                return {"symbol_requested": symbol, "error": "network_failure", "fetched_at_utc": utc()}
            time.sleep(2 ** (attempt + 1))
        except ValueError:
            return {"symbol_requested": symbol, "error": "invalid_JSON_or_response_shape", "fetched_at_utc": utc()}


def normalize_exchange(p):
    value = str(p.get("exchangeShortName") or p.get("exchange") or "").upper().strip()
    return {"NASDAQ GLOBAL SELECT": "NASDAQ", "NASDAQ GLOBAL MARKET": "NASDAQ",
            "NASDAQ CAPITAL MARKET": "NASDAQ", "NEW YORK STOCK EXCHANGE": "NYSE",
            "NYSE AMERICAN": "AMEX", "NYSE MKT": "AMEX"}.get(value, value)


def assess_profile(item, payload):
    result = {**item, "profile_status": "review", "profile_reasons": "", "cik": "", "isin": "",
              "profile_company_name": "", "profile_is_adr": "", "profile_is_fund": "",
              "profile_exchange": "", "profile_currency": "", "profile_fetched_at": payload.get("fetched_at_utc", "")}
    data = payload.get("data")
    if not isinstance(data, list) or len(data) != 1:
        result["profile_reasons"] = payload.get("error", "profile_empty_or_ambiguous")
        return result
    p = data[0]
    if not isinstance(p, dict):
        result["profile_reasons"] = "invalid_profile_record"
        return result
    reasons = []
    if p.get("symbol") != item["symbol"]:
        reasons.append("symbol_conflict")
    exchange = normalize_exchange(p)
    if exchange != item["exchange"]:
        reasons.append("exchange_conflict")
    for flag in ["isEtf", "isFund"]:
        if p.get(flag) is not False:
            reasons.append(flag + "_true_or_unknown")
    if p.get("isActivelyTrading") is not True:
        reasons.append("inactive_or_unknown")
    if not isinstance(p.get("isAdr"), bool):
        reasons.append("ADR_flag_unknown")
    cik = str(p.get("cik") or "").strip()
    if re.fullmatch(r"[0-9]{1,10}", cik) and int(cik) > 0:
        cik = cik.zfill(10)
    else:
        cik = ""
        reasons.append("CIK_missing_or_invalid")
    isin = str(p.get("isin") or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
        reasons.append("ISIN_missing_or_invalid")
    if item["v2_type"] == "adr" and p.get("isAdr") is False:
        reasons.append("directory_ADR_vs_profile_conflict")
    if item["v2_type"] == "common_stock" and p.get("isAdr") is True:
        reasons.append("directory_common_vs_profile_ADR_conflict")
    if item["v2_type"] not in {"common_stock", "adr"}:
        reasons.append("instrument_documentary_check_pending")
    if not item["official_symbol"]:
        reasons.append("target_directory_listing_unresolved")
    if item["mapping_pending"] == "True":
        reasons.append("cross_provider_identity_mapping_pending")
    if item["legacy_reason"]:
        reasons.append("historical_identity_review_pending")
    # Profiles are another provider check, not proof that every classification is correct.
    result.update(profile_status="review" if reasons else "profile_consistent_candidate",
        profile_reasons=";".join(reasons), cik=cik, isin=isin,
        profile_company_name=p.get("companyName", ""), profile_is_adr=p.get("isAdr", ""),
        profile_is_fund=p.get("isFund", ""), profile_exchange=exchange,
        profile_currency=p.get("currency", ""))
    return result


def cache_path(cache, symbol):
    return cache / (hashlib.sha256(symbol.encode()).hexdigest() + ".json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=BASE / "universe_review_v2" / "input")
    parser.add_argument("--output-dir", type=Path, default=BASE / "data" / "universe_review_v2")
    parser.add_argument("--fetch-profiles", action="store_true")
    parser.add_argument("--queue", choices=["exceptions", "all"], default="exceptions")
    parser.add_argument("--requests-per-minute", type=float, default=120)
    parser.add_argument("--max-new-requests", type=int, help="Optional per-run request cap; cache is resumable")
    parser.add_argument("--retry-errors", action="store_true")
    args = parser.parse_args()
    output = None
    try:
        if args.requests_per_minute <= 0 or (args.max_new_requests is not None and args.max_new_requests < 0):
            raise ValueError("Invalid rate limit or request cap.")
        summary, audit, mapping, queue = reconcile(args.input_dir)
        snapshot_hash = hashlib.sha256((args.input_dir / "summary.json").read_bytes()).hexdigest()[:12]
        output = args.output_dir / snapshot_hash
        output.mkdir(parents=True, exist_ok=True)
        write_csv(output / "reconciliation_audit.csv", audit)
        write_csv(output / "proposed_symbol_mappings.csv", mapping,
                  ["fmp_symbol", "official_symbol", "exchange", "target_candidate_id", "official_security_name",
                   "fmp_company_name", "target_v1_decision", "target_v2_type", "mapping_status"])
        write_csv(output / "profile_queue.csv", queue)
        source_hashes = {name: hashlib.sha256((args.input_dir / name).read_bytes()).hexdigest()
                         for name in ["summary.json", "included_candidates.csv", "excluded.csv", "needs_review.csv"]}
        overview = {"version": VERSION, "created_at_utc": utc(), "source_hashes": source_hashes,
                    "source_snapshot_started_at": summary["started_at_utc"],
                    "original_rows": len(audit), "actions": dict(Counter(r["v2_action"] for r in audit)),
                    "proposed_mappings": len(mapping), "profile_queue_rows": len(queue),
                    "unique_profile_symbols": len({r["symbol"] for r in queue}),
                    "profile_queue_priorities": dict(Counter(r["priority"] for r in queue)),
                    "final_universe_approved": False, "database_writes": False,
                    "fund_policy": "Investment funds excluded; BDC/fund ambiguities remain reviewable. REIT common shares are not excluded solely for being REITs."}
        write_json(output / "reconciliation_summary.json", overview)
        print("[RECONCILED]", output)
        print(json.dumps(overview["actions"], indent=2))
        print("Profile queue:", overview["profile_queue_priorities"])
        cache = output / "profiles"
        cache.mkdir(exist_ok=True)
        selected = [r for r in queue if args.queue == "all" or r["priority"] == "exception"]
        # Resolve exceptions first when collecting the full queue.
        symbols = list(dict.fromkeys(r["symbol"] for r in sorted(
            selected, key=lambda r: (r["priority"] != "exception", r["symbol"]))))
        pending = []
        for symbol in symbols:
            path = cache_path(cache, symbol)
            if not path.exists() or (args.retry_errors and "error" in json.loads(path.read_text(encoding="utf-8"))):
                pending.append(symbol)
        if args.fetch_profiles and pending:
            if args.max_new_requests is not None:
                pending = pending[:args.max_new_requests]
            print(f"New profile requests this run: {len(pending)}; rate cap={args.requests_per_minute}/min")
            print("Existing cache entries will be reused. No MySQL connection is made.")
            key = getpass.getpass("FMP API Key (hidden): ").strip() if pending else ""
            if pending and not key:
                raise ValueError("API key is empty.")
            last_request = 0.0
            for index, symbol in enumerate(pending, 1):
                time.sleep(max(0, 60 / args.requests_per_minute - (time.monotonic() - last_request)))
                last_request = time.monotonic()
                payload = fetch_profile(symbol, key)
                path = cache_path(cache, symbol)
                temp = path.with_suffix(".tmp")
                write_json(temp, payload)
                temp.replace(path)
                if index == 1 or index % 25 == 0 or index == len(pending):
                    print(f"[PROFILES] {index}/{len(pending)}; last={symbol}; cached={path.name[:12]}")
        assessments = []
        missing = 0
        for item in queue:
            path = cache_path(cache, item["symbol"])
            if path.exists():
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("symbol_requested") != item["symbol"]:
                    raise ValueError("Profile cache identity mismatch.")
                assessments.append(assess_profile(item, payload))
            else:
                missing += 1
        if assessments:
            # A shared CIK is legitimate for share classes; a reused ISIN across
            # distinct proposed securities requires review rather than deletion.
            isin_ids = defaultdict(set)
            for row in assessments:
                if row["isin"]:
                    isin_ids[row["isin"]].add(row["candidate_id"])
            for row in assessments:
                if row["isin"] and len(isin_ids[row["isin"]]) > 1:
                    row["profile_status"] = "review"
                    row["profile_reasons"] = (row["profile_reasons"] + ";ISIN_used_by_multiple_candidate_ids").lstrip(";")
            write_csv(output / "profile_assessment.csv", assessments)
            write_csv(output / "profile_exceptions.csv", [r for r in assessments if r["profile_status"] == "review"],
                      list(assessments[0]))
        write_json(output / "profile_progress.json", {"updated_at_utc": utc(), "queue_selected": args.queue,
            "assessed_queue_rows": len(assessments), "uncached_queue_rows": missing,
            "statuses": dict(Counter(r["profile_status"] for r in assessments)),
            "final_universe_approved": False, "database_writes": False})
        print("Cached/assessed queue rows:", len(assessments), "; uncached:", missing)
        print("No final universe has been approved. Upload profile_progress.json and profile assessment CSVs after collection.")
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f"[STOPPED] {type(error).__name__}: {error}")
        print("Completed profile files are retained; rerun the same command to resume. No database was changed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
