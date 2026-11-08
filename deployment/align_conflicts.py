#!/usr/bin/env python3
"""Resolve egychat/Hatif merge conflicts against upstream Chatwoot by policy.

The fork survives upstream merges by keeping upstream's side and re-applying its brand
rule inside it - never by restoring our whole side of a file (that silently reverts
upstream's changes to shared files). Feature files where both sides added distinct code
are unioned, and files the fork deliberately trims keep our side.

A conflicted path with no policy ABORTS the run: the script never guesses.

Strategies (per path, in POLICY):
  theirs        - upstream's side verbatim
  theirs_brand  - upstream's side, then the brand rule (standalone "Chatwoot" -> "Hatif")
  theirs_insert - upstream's side, with fork lines inserted after the first line matching
                  "insert_after" (for a fork panel that lives inside an upstream one)
  ours          - keep our side
  union         - composed from parts, each of which may be "ours", "theirs" or literal text

Any entry may also carry "replace": [[old, new], ...], literal replacements applied to the
resolved lines - use it for brand values the word rule cannot reach (an e-mail address).

Usage:
  align_conflicts.py            # dry run: report what each conflicted file would get
  align_conflicts.py --apply    # rewrite the conflicted files (then run mark_resolved)
  align_conflicts.py --explain  # print the policy table
  align_conflicts.py --self-test# check the resolver against fixtures
"""
import json
import os
import re
import subprocess
import sys

APP_DIR = os.environ.get("CHATWOOT_DIR") or os.getcwd()
LOCALE_PREFIX = "app/javascript/dashboard/i18n/locale/en/"
WORD = re.compile(r"(?<![A-Za-z])Chatwoot(?![A-Za-z])")

POLICY = {
    # --- brand rule inside upstream's text ------------------------------------------
    f"{LOCALE_PREFIX}*": {"strategy": "theirs_brand"},
    "app/views/installation/onboarding/index.html.erb": {"strategy": "theirs_brand"},
    "app/views/super_admin/devise/sessions/new.html.erb": {"strategy": "theirs_brand"},
    # --- upstream's wording, backend locale is left unbranded by the fork -----------
    "config/locales/en.yml": {"strategy": "theirs"},
    # --- the fork deliberately trims upstream content -------------------------------
    "config/installation_config.yml": {"strategy": "ours"},
    # --- both sides added distinct code; compose them -------------------------------
    "app/services/whatsapp/webhook_setup_service.rb": {
        "strategy": "union",
        "parts": [
            {"src": "ours", "drop_blank": True},
            {"src": "theirs", "drop_blank": True},
        ],
        "blank_before": [r"^\s*def\s"],
    },
    "app/controllers/super_admin/app_configs_controller.rb": {
        # upstream reworks the captain keys; our only addition here is the softphone group
        "strategy": "theirs_insert",
        "insert_from_ours": [r"'softphone' =>"],
        "terminate_before_insert": True,
    },
    # --- v4.19 rebuilt the Super Admin shell (sidebar, tabs, i18n text) ---------------
    # Upstream's layout wins; only the brand values we own are re-applied on top of it.
    "app/views/super_admin/application/_navigation.html.erb": {"strategy": "theirs"},
    "app/views/super_admin/settings/show.html.erb": {
        "strategy": "theirs",
        "replace": [["sales@chatwoot.com", "info@egytelecoms.com"]],
    },
    # The per-account softphone pairing stays a card above the maintenance actions.
    "app/views/super_admin/accounts/show.html.erb": {
        "strategy": "theirs_insert",
        "insert_after": r'id="panel-maintenance"',
        "insert": [
            '  <div class="rounded-xl border border-n-weak bg-n-solid-1 mt-6">',
            '    <%= render "softphone_connection", page: page %>',
            '  </div>',
        ],
    },
    # db/schema.rb follows the database: take upstream's dump, db:migrate rewrites it.
    "db/schema.rb": {"strategy": "theirs"},
}


# Files where the fork adds a small amount of code to a large upstream file. A merge that
# touches our additions is NOT auto-resolvable by policy (union would concatenate whole
# sides and corrupt the file) - the resolver stops and a human keeps our hunk. These are the
# paths to look at when it aborts, and verify_customizations.sh asserts each one survived:
#   config/routes.rb                                     -> namespace :softphone route
#   app/controllers/api/v1/accounts/agents_controller.rb  -> softphone_enabled is admin-only
#   app/views/api/v1/models/_user.json.jbuilder           -> exposes softphone_enabled
#   app/views/api/v1/models/_agent.json.jbuilder          -> exposes softphone_enabled
#   app/models/user.rb                                    -> softphone_enabled annotation
#   db/schema.rb                                          -> version + softphone_enabled column
HAND_RESOLVE_HINTS = {
    "config/routes.rb": "keep the softphone namespace (POST :account_id/softphone/session)",
    "app/controllers/api/v1/accounts/agents_controller.rb": "keep :softphone_enabled, admin-only",
    "app/views/api/v1/models/_user.json.jbuilder": "keep json.softphone_enabled",
    "app/views/api/v1/models/_agent.json.jbuilder": "keep json.softphone_enabled",
}


def policy_for(path):
    if path in POLICY:
        return POLICY[path]
    for pattern, entry in POLICY.items():
        if pattern.endswith("*") and path.startswith(pattern[:-1]):
            return entry
    return None


def conflicted_files():
    out = subprocess.run(["git", "-C", APP_DIR, "diff", "--name-only", "--diff-filter=U"],
                         capture_output=True, text=True, check=True).stdout
    return [line for line in out.split("\n") if line.strip()]


def parse_blocks(text):
    """Split into ('text', lines) and ('conflict', ours, theirs) parts."""
    lines = text.split("\n")
    parts, i = [], 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("<<<<<<<"):
            i += 1
            ours = []
            while not lines[i].startswith("======="):
                ours.append(lines[i])
                i += 1
            i += 1
            theirs = []
            while not lines[i].startswith(">>>>>>>"):
                theirs.append(lines[i])
                i += 1
            i += 1
            parts.append(("conflict", ours, theirs))
            continue
        if line.startswith("=======") or line.startswith(">>>>>>>") or line.startswith("|||||||"):
            raise ValueError(f"stray conflict marker: {line!r}")
        parts.append(("text", [line]))
        i += 1
    return parts


def brand(lines):
    return [WORD.sub("Hatif", line) for line in lines]


def apply_policy(entry, ours, theirs):
    strategy = entry["strategy"]
    if strategy == "theirs":
        out = list(theirs)
    elif strategy == "theirs_brand":
        out = brand(theirs)
    elif strategy == "ours":
        out = list(ours)
    elif strategy == "theirs_insert":
        out = list(theirs)
        insert = list(entry.get("insert", []))
        selectors = entry.get("insert_from_ours", [])
        if selectors:
            insert += [line for line in ours
                       if any(re.search(selector, line) for selector in selectors)]
        anchor = entry.get("insert_after")
        if anchor:
            for index, line in enumerate(out):
                if re.search(anchor, line):
                    position = index + 1
                    break
            else:
                raise ValueError(f"insert anchor not found: {anchor}")
        else:
            position = len(out)
        # Appending a hash entry to upstream's literal needs its last line terminated.
        if insert and entry.get("terminate_before_insert") and position > 0:
            previous = out[position - 1]
            if previous.strip() and not previous.rstrip().endswith(","):
                out[position - 1] = previous.rstrip() + ","
        out[position:position] = insert
    elif strategy == "union":
        out = []
        for part in entry["parts"]:
            src = part["src"]
            chunk = {"ours": ours, "theirs": theirs}.get(src, [part.get("value", "")])
            if part.get("drop_blank"):
                chunk = [line for line in chunk if line.strip()]
            if part.get("brand"):
                chunk = brand(chunk)
            out.extend(chunk)
        for pattern in entry.get("blank_before", []):
            final = []
            for line in out:
                if re.match(pattern, line) and final and final[-1].strip():
                    final.append("")
                final.append(line)
            out = final
    else:
        raise ValueError(f"unknown strategy: {strategy}")

    for old, new in entry.get("replace", []):
        out = [line.replace(old, new) for line in out]
    return out


def resolve_file(path, entry, apply_changes):
    with open(path, encoding="utf-8") as fh:
        parts = parse_blocks(fh.read())
    resolved, blocks = [], 0
    for part in parts:
        if part[0] == "text":
            resolved.extend(part[1])
            continue
        blocks += 1
        resolved.extend(apply_policy(entry, part[1], part[2]))
    text = "\n".join(resolved)
    if "<<<<<<<" in text or ">>>>>>>" in text:
        raise ValueError(f"{path}: markers survived resolution")
    if apply_changes:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    return blocks


def syntax_check(path):
    if path.endswith(".rb"):
        cmd = ["ruby", "-c", path]
    elif path.endswith(".json"):
        with open(path, encoding="utf-8") as fh:
            json.load(fh)
        return None
    elif path.endswith((".yml", ".yaml")):
        cmd = ["ruby", "-ryaml", "-e", f"YAML.load_file('{path}')"]
    else:
        return None
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=APP_DIR)
    return None if result.returncode == 0 else (result.stdout + result.stderr).strip()


def self_test():
    fixtures = [
        # (name, entry, ours, theirs, expected)
        ("theirs_brand view", POLICY["app/views/super_admin/devise/sessions/new.html.erb"],
         ['    <title>SuperAdmin | Hatif</title>'],
         ['    <meta name="robots" content="noindex">', '    <title>SuperAdmin | Chatwoot</title>'],
         ['    <meta name="robots" content="noindex">', "    <title>SuperAdmin | Hatif</title>"]),
        ("theirs verbatim", POLICY["config/locales/en.yml"],
         [], ["    billing:", "      invalid_currency: Invalid billing currency"],
         ["    billing:", "      invalid_currency: Invalid billing currency"]),
        ("ours", POLICY["config/installation_config.yml"],
         [], ["- name: CHATWOOT_SHOPIFY_PLANS", "  value: []"],
         []),
        ("union blank_before", POLICY["app/services/whatsapp/webhook_setup_service.rb"],
         ["  include Whatsapp::WebhookManagedExternally", ""],
         ["  attr_reader :registration_error", "", "  def initialize(channel, waba_id = nil, access_token = nil, is_coexistence: nil)"],
         ["  include Whatsapp::WebhookManagedExternally", "  attr_reader :registration_error", "",
          "  def initialize(channel, waba_id = nil, access_token = nil, is_coexistence: nil)"]),
        ("theirs_insert_from_ours controller",
         POLICY["app/controllers/super_admin/app_configs_controller.rb"],
         ["      'captain' => %w[CAPTAIN_OPEN_AI_API_KEY],", "      'softphone' => SOFTPHONE_CONFIGS"],
         ["      'captain' => %w[CAPTAIN_OPEN_AI_API_KEY", "                      CAPTAIN_OPENROUTER_API_KEY]"],
         ["      'captain' => %w[CAPTAIN_OPEN_AI_API_KEY", "                      CAPTAIN_OPENROUTER_API_KEY],",
          "      'softphone' => SOFTPHONE_CONFIGS"]),
        ("brand word boundary", {"strategy": "theirs_brand"},
         [], ['"UPDATE_CHATWOOT": "An update {latestChatwootVersion} for Hatif is available."',
              '"X": "not a problem with Chatwoot."'],
         ['"UPDATE_CHATWOOT": "An update {latestChatwootVersion} for Hatif is available."',
          '"X": "not a problem with Hatif."']),
        ("theirs_insert inside upstream panel", POLICY["app/views/super_admin/accounts/show.html.erb"],
         ['  <%= render partial: "softphone_connection", locals: { page: page } %>'],
         ['<div role="tabpanel" id="panel-maintenance" data-tab-panel="maintenance">',
          '  <div class="rounded-xl border">',
          '    <%= render "seed_data", page: page %>',
          '  </div>',
          '</div>'],
         ['<div role="tabpanel" id="panel-maintenance" data-tab-panel="maintenance">',
          '  <div class="rounded-xl border border-n-weak bg-n-solid-1 mt-6">',
          '    <%= render "softphone_connection", page: page %>',
          '  </div>',
          '  <div class="rounded-xl border">',
          '    <%= render "seed_data", page: page %>',
          '  </div>',
          '</div>']),
        ("theirs_with_replace e-mail", POLICY["app/views/super_admin/settings/show.html.erb"],
         [], ['    <%= t("super_admin.settings.contact_for_help") %> <span>sales@chatwoot.com</span>'],
         ['    <%= t("super_admin.settings.contact_for_help") %> <span>info@egytelecoms.com</span>']),
    ]
    failures = 0
    for name, entry, ours, theirs, expected in fixtures:
        got = apply_policy(entry, ours, theirs)
        ok = got == expected
        failures += 0 if ok else 1
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
        if not ok:
            print(f"      expected {expected}")
            print(f"      got      {got}")
    print(f"\nself-test: {len(fixtures) - failures}/{len(fixtures)} passed")
    return 1 if failures else 0


def main():
    if "--self-test" in sys.argv:
        return self_test()
    if "--explain" in sys.argv:
        for pattern, entry in POLICY.items():
            print(f"{pattern:<60} {entry['strategy']}")
        return 0

    files = conflicted_files()
    if not files:
        print("no conflicted files")
        return 0

    unknown, planned = [], []
    for path in files:
        entry = policy_for(path)
        (planned if entry else unknown).append((path, entry))

    if unknown:
        print("NO POLICY for these conflicted files - resolve them by hand and add a policy:")
        for path, _ in unknown:
            print(f"  {path}")
        print("\nPolicy table is in deployment/align_conflicts.py")
        return 2

    apply_changes = "--apply" in sys.argv
    failures = 0
    for path, entry in planned:
        full = f"{APP_DIR}/{path}"
        try:
            blocks = resolve_file(full, entry, apply_changes)
        except ValueError as exc:
            print(f"  FAIL {path}: {exc}")
            failures += 1
            continue
        print(f"  {'resolved' if apply_changes else 'would resolve'} {path} "
              f"[{entry['strategy']}, {blocks} block(s)]")
        if apply_changes:
            problem = syntax_check(path)
            if problem:
                print(f"  FAIL syntax after resolution: {path}\n{problem}")
                failures += 1

    if failures:
        print(f"\n{failures} file(s) failed - do not continue")
        return 1
    if apply_changes:
        subprocess.run(["git", "-C", APP_DIR, "add", "--"] + [p for p, _ in planned], check=True)
        print("\nall conflicted files resolved and staged")
    else:
        print("\ndry run only - pass --apply to rewrite")
    return 0


if __name__ == "__main__":
    sys.exit(main())
