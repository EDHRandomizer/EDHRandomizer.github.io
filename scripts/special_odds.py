"""How often each special round comes up with the default settings (simulated drafts).

    python scripts/special_odds.py [drafts]

Rarity is shown for reference only: odds come from each round's frequency (api/special_rounds.py).
"""
import collections
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api import special_rounds as sr                      # noqa: E402
from api.draft_engine import DEFAULT_SETTINGS              # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
settings = dict(DEFAULT_SETTINGS, pickSeconds=DEFAULT_SETTINGS.get('pickSeconds') or 30)
count, drafts = collections.Counter(), collections.Counter()
for seed in range(N):
    keys = [e['special'] for e in sr.build_schedule(settings, random.Random(seed)) if e.get('special')]
    count.update(keys)
    drafts.update(set(keys))
off = set(settings.get('disabledSpecials') or [])
rollable = sr.rollable(off)
total = sum(sr.roll_weight(k) for k in rollable)
print(f'{N} drafts, {settings["spellRounds"]} card picks + {settings["landRounds"]} land picks; '
      f'{sum(count.values()) / N:.1f} special rounds per draft\n')
print(f'{"round":20} {"rarity":9} {"frequency":10} {"share":>6} {"per draft":>9} {"in drafts":>9}')
order = ['common', 'uncommon', 'rare', 'mythic']
for key, spec in sorted(sr.SPECIAL_ROUNDS.items(), key=lambda kv: (order.index(kv[1]['rarity']), -sr.roll_weight(kv[0]), kv[0])):
    share = f'{100 * sr.roll_weight(key) / total:.1f}%' if key in rollable else '-'
    note = ' (off by default)' if key in off else ' (disabled)' if spec.get('disabled') else \
        ' (land picks only)' if spec.get('land_round') else ' (always last pick)' if spec.get('scheduled') else ''
    print(f'{key:20} {spec["rarity"]:9} {sr.frequency(key):10} {share:>6} {count[key] / N:>9.2f} {100 * drafts[key] / N:>8.0f}%{note}')
