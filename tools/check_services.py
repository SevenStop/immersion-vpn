"""Ask every streaming service its question, and say which questions no longer work.

Runs once a week on GitHub (see .github/workflows/services.yml), because services change their
websites without telling anyone. "Wrong country" is a good answer: the question still works.
Bad are no clear answer, and a service that accepts a country where it does not exist.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from immersionvpn import netcheck, netflix, services  # noqa: E402

TRIES, PAUSE = 3, 20


def main() -> int:
    answers, left = {}, list(services.ALL.values())
    for number in range(TRIES):  # A site may just be slow at the moment.
        if number:
            time.sleep(PAUSE)
        found = services.ask_all(left)
        answers.update(found)
        left = [service for service in left if found[service.key][0] == netflix.ERROR]
        if not left:
            break
    print("| Service | Answer | Country |\n| --- | --- | --- |")
    for key, (status, country) in answers.items():
        print(f"| {services.ALL[key].name} | {status} | {country} |")
    seen = netcheck.current_address()
    strange = [service for service in services.ALL.values() if seen and not service.names_country
               and answers[service.key][0] in (netflix.FULL, services.COUNTRY)
               and not services.offered_in(service, seen.country_code)]
    for text, found in (("No clear answer", left), ("Accepts any country", strange)):
        if found:
            print(f"\n{text}: " + ", ".join(service.name for service in found))
    return 1 if left or strange else 0


if __name__ == "__main__":
    sys.exit(main())
