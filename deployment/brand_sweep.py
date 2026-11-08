#!/usr/bin/env python3
"""Re-apply the Hatif brand rule to dashboard locale strings upstream added.

After merging an upstream Chatwoot release, the *auto-merged* regions can quietly bring
back user-facing "Chatwoot" strings (only the conflicted hunks get reviewed). This script
rewrites those, and only those:

  * JSON *values* only - a key name is never renamed, so UPDATE_CHATWOOT stays,
  * "Chatwoot" is replaced only when it is a standalone word, so placeholders such as
    {latestChatwootVersion} keep working,
  * lines without a key/value separator are reported, never guessed at,
  * every rewritten file is re-parsed as JSON before the script exits.

Usage:
  python3 deployment/brand_sweep.py            # dry run, prints what it would change
  python3 deployment/brand_sweep.py --apply    # rewrite in place
"""
import json
import os
import re
import sys

ROOT = os.environ.get("CHATWOOT_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCALE_DIR = os.path.join(ROOT, "app/javascript/dashboard/i18n/locale/en")
WORD = re.compile(r"(?<![A-Za-z])Chatwoot(?![A-Za-z])")
APPLY = "--apply" in sys.argv

if not os.path.isdir(LOCALE_DIR):
    sys.exit(f"locale directory not found: {LOCALE_DIR}")

total = 0
for name in sorted(os.listdir(LOCALE_DIR)):
    if not name.endswith(".json"):
        continue
    path = os.path.join(LOCALE_DIR, name)
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    hits, skipped = 0, []
    for i, line in enumerate(lines):
        if "Chatwoot" not in line:
            continue
        sep = line.find('": ')
        if sep == -1:
            skipped.append(i + 1)
            continue
        head, value = line[: sep + 3], line[sep + 3 :]
        new_value, n = WORD.subn("Hatif", value)
        if n:
            lines[i] = head + new_value
            hits += n
    if hits:
        total += hits
        print(f"{name}: {hits} value occurrence(s)")
        if APPLY:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines))
            with open(path, encoding="utf-8") as fh:
                json.load(fh)
    if skipped:
        print(f"  {name}: lines without a key/value separator left alone: {skipped}")

# The Super Admin shell is upstream's design but our brand. v4.19 moved its page title, the
# logo alt text, the sidebar name and the support address into shared partials and locale
# keys, which the JSON pass above cannot reach. Exact anchors only: an anchor that is gone
# is reported here, and verify_customizations.sh fails the align gate on the final tree, so
# a silent branding loss never reaches the services.
SHELL_RULES = [
    (
        "app/views/super_admin/application/_standalone.html.erb",
        [
            ("<title>SuperAdmin | Chatwoot</title>", "<title>SuperAdmin | Hatif</title>"),
            ('alt="Chatwoot"', 'alt="Hatif"'),
        ],
    ),
    (
        "app/views/super_admin/application/_brand.html.erb",
        [('link_to "Chatwoot"', 'link_to "Hatif"')],
    ),
    (
        "app/views/super_admin/settings/show.html.erb",
        [("sales@chatwoot.com", "info@egytelecoms.com")],
    ),
    (
        "config/locales/en.yml",
        [
            (
                "Unauthorized premium changes detected in Chatwoot.",
                "Unauthorized premium changes detected in Hatif.",
            )
        ],
    ),
]

for rel, rules in SHELL_RULES:
    path = os.path.join(ROOT, rel)
    if not os.path.isfile(path):
        print(f"  {rel}: missing (upstream may have renamed it) - brand not re-applied")
        continue
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    hits = 0
    for old, new in rules:
        found = text.count(old)
        if not found:
            if new not in text:
                print(f"  {rel}: anchor not found: {old!r}")
            continue
        text = text.replace(old, new)
        hits += found
    if hits:
        total += hits
        print(f"{rel}: {hits} brand anchor(s)")
        if APPLY:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

print(f"total: {total} occurrence(s) | mode: {'APPLIED' if APPLY else 'DRY RUN'}")
