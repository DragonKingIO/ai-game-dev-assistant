"""Per-Google-subject CU accounting inside one locked preview6 campaign."""
from decimal import Decimal
import hashlib
import json
import math
import os
import re


class PrelaunchNotSubmitted(RuntimeError):
    """Trusted invoke callback guarantees compute never started and no allocation was submitted."""


def amount(value):
    n = Decimal(str(value))
    if not n.is_finite() or n < 0:
        raise ValueError("invalid CU")
    return n


def extension_amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,6})(?:\.[0-9]{1,2})?", value):
        raise ValueError("Enter the additional CU as a decimal with at most two decimal places")
    result = amount(value)
    if not result:
        raise ValueError("Additional CU must be positive")
    return result


def total_authorization(ledger):
    total = amount(ledger["total"])
    if not 0 < amount(ledger["reserve"]) < total <= 5:
        raise ValueError("invalid base campaign ceiling")
    entries = ledger.get("budget_extensions", [])
    if not isinstance(entries, list):
        raise ValueError("invalid budget extension history")
    seen = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"approval_id", "additional_cu", "previous_total_cu"}
                or not isinstance(entry["approval_id"], str)
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", entry["approval_id"])
                or entry["approval_id"] in seen or entry["previous_total_cu"] != str(total)):
            raise ValueError("invalid budget extension history")
        seen.add(entry["approval_id"])
        total += extension_amount(entry["additional_cu"])
    return total


def subject_key(issuer, subject):
    # The caller has verified these claims. Never infer the subject from an alias or email.
    if issuer not in ("accounts.google.com", "https://accounts.google.com"):
        raise ValueError("unverified Google issuer")
    if not isinstance(subject, str) or not re.fullmatch(r"[!-~]{1,255}", subject):
        raise ValueError("missing or invalid Google subject")
    return hashlib.sha256(json.dumps(["https://accounts.google.com", subject],
                                    separators=(",", ":")).encode()).hexdigest()


def owner_of(ledger, index):
    row = ledger["attempts"][index]
    meter = ledger["multi_meter"]
    if index < meter["legacy_count"]:
        if "compute_subject" in row:
            raise ValueError("ambiguous legacy attempt")
        return meter["origin"]
    return row["compute_subject"]


def observe(ledger, binding, reading):
    """Mutate only the locked in-memory ledger. Caller publishes via compute.save."""
    owner = binding.account
    fields = {"balance", "rate", "active", "epoch"}
    if set(reading) == fields | {"verified_subject_key"}:
        observed_subject = reading["verified_subject_key"]
        if not isinstance(observed_subject, str) or not re.fullmatch(r"[a-f0-9]{64}", observed_subject):
            raise ValueError("invalid verified compute subject key")
    elif set(reading) == fields | {"iss", "sub"}:
        observed_subject = subject_key(reading["iss"], reading["sub"])
    else:
        raise ValueError("expected exactly one verified compute identity")
    if observed_subject != owner:
        raise ValueError("compute usage subject mismatch")
    if (type(reading.get("active")) is not int or reading["active"] < 0 or
            not isinstance(reading.get("epoch"), (int, float)) or not math.isfinite(reading["epoch"])):
        raise ValueError("invalid account usage reading")
    if type(reading.get("rate")) not in (float, int):
        raise ValueError("invalid account usage rate")
    amount(reading["rate"])
    balance = amount(reading["balance"])
    if "multi_meter" not in ledger:
        if owner != binding.origin or any("compute_subject" in r for r in ledger["attempts"]):
            raise ValueError("original verified subject required for first adoption")
        baseline = amount(ledger["baseline"])
        debit = max(amount(ledger["max_observed_debit"]), baseline - balance)
        legacy = dict(baseline=ledger["baseline"], last_balance=str(balance), max_observed_debit=str(debit))
        del ledger["baseline"], ledger["max_observed_debit"]
        ledger["multi_meter"] = dict(version=1, origin=owner, legacy_count=len(ledger["attempts"]),
                                     accounts={owner: legacy})
    m = ledger["multi_meter"]
    if m["version"] != 1 or m["origin"] != binding.origin:
        raise ValueError("campaign origin mismatch")
    accounts = m["accounts"]
    if owner not in accounts:
        if reading["active"] or amount(reading["rate"]):
            raise ValueError("new compute subject requires an idle opening reading")
        accounts[owner] = dict(baseline=str(balance), last_balance=str(balance), max_observed_debit="0")
    row = accounts[owner]
    if reading["epoch"] < row.get("last_sample_epoch", 0):
        raise ValueError("stale account usage reading")
    previous = amount(row["last_balance"])
    if reading["epoch"] == row.get("last_sample_epoch") and balance != previous:
        raise ValueError("conflicting balance at the same sample time")
    # Credits (top-ups, renewals and corrections) never undo already observed spend.
    debit = amount(row["max_observed_debit"]) + max(Decimal(0), previous - balance)
    row.update(last_sample_epoch=reading["epoch"], last_balance=str(balance), max_observed_debit=str(debit))
    return {k: reading[k] for k in ("balance", "active", "rate", "epoch")} | {"compute_subject": owner}


def remaining(ledger):
    m = ledger["multi_meter"]
    accounts = m["accounts"]
    if (m["version"] != 1 or m["origin"] not in accounts or type(m["legacy_count"]) is not int
            or not 0 <= m["legacy_count"] <= len(ledger["attempts"])):
        raise ValueError("invalid campaign meter")
    total = total_authorization(ledger)
    held = dict.fromkeys(accounts, Decimal(0))
    for i, row in enumerate(ledger["attempts"]):
        key = owner_of(ledger, i)
        held[key] = max(held[key], amount(row["prior_debit"])) + amount(row["hold"])
    debit = sum(max(held[k], amount(account["max_observed_debit"])) for k, account in accounts.items())
    return max(Decimal(0), total - amount(ledger["reserve"]) - debit)


def approval_id_valid(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value)


def balance_policy(ledger):
    if "account_balance_authorization" not in ledger:
        return False
    policy = ledger["account_balance_authorization"]
    if ("multi_meter" not in ledger or not isinstance(policy, dict)
            or set(policy) != {"approval_id", "previous_total_cu"}
            or not approval_id_valid(policy["approval_id"])
            or policy["previous_total_cu"] != str(total_authorization(ledger))):
        raise ValueError("invalid account-balance authorization")
    return True


def balance_available(ledger, reading):
    if reading["active"] or amount(reading["rate"]):
        return Decimal(0)
    return max(Decimal(0), amount(reading["balance"]) - amount(ledger["reserve"]))


def unsettled(directory, ledger):
    return has_lease(directory, ledger) or any(
        row["state"] in ("reserved", "finished") for row in ledger["attempts"])


def compute_dir(directory, ledger, key):
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("invalid compute subject key")
    return directory / ("compute" if key == ledger["multi_meter"]["origin"] else "compute-" + key)


def has_lease(directory, ledger):
    if "multi_meter" not in ledger:
        return (directory / "compute/job.json").exists()
    return any(os.path.lexists(compute_dir(directory, ledger, key) / "job.json")
               for key in ledger["multi_meter"]["accounts"])


def attempt_dir(directory, ledger, index):
    if "multi_meter" not in ledger:
        return directory / "compute"
    return compute_dir(directory, ledger, owner_of(ledger, index))


class Binding:
    """Trusted upper layer supplies both callbacks bound to one immutable credential route."""
    def __init__(self, *, campaign_identity, origin_claims, compute_claims, usage, invoke):
        self.campaign_identity = campaign_identity
        self.origin = subject_key(*origin_claims)
        self.account = subject_key(*compute_claims)
        self.usage = usage
        self.invoke = invoke

    def check(self, directory):
        info = directory.stat()
        if (info.st_dev, info.st_ino) != self.campaign_identity:
            raise ValueError("not the authorized cumulative campaign")
