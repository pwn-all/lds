"""Reading a stand page's results (tests/support/pages/README.md)."""

import json


def result_js(key: str) -> str:
    """An expression for the control method 'evaluate' that gives the stand page's result `key` (None until the page
    wrote it). It reads the DOM, so it works from LDS's isolated world too, which does not see the page's globals."""
    return f"JSON.parse(document.documentElement.dataset[{json.dumps(key)}] ?? 'null')"
