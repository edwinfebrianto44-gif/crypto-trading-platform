"""OJK press-release list (SPEC §B.8 source ``ojk_press``: kind html, ``parser: ojk_html``).

The "Siaran Pers" page (about 390 KB, SharePoint) lists releases as ``li.list-group-item`` entries with a
date ("16 Desember 2026"), a title link ``a.group-item-title`` whose text starts with "Siaran Pers:" (removed)
and a ``div.caption`` description. Parsing is shared with ``app/intel/bi_html.py``: it never raises on
unexpected HTML and falls back to every link to a release page when no list entry is recognised.
"""

from __future__ import annotations

import re

from app.intel.bi_html import MAX_LIST_ITEMS, ListLayout, parse_press_list
from app.intel.feeds import RawItem

OJK_LAYOUT = ListLayout(
    item_tag="li",
    item_class="list-group-item",
    title_class="group-item-title",
    summary_class="caption",
    link_pattern=re.compile(r"/siaran-pers/Pages/[^/?#]+\.aspx", re.IGNORECASE),
    title_prefixes=("Siaran Pers:",),
)


def parse_ojk_press_list(
    html_text: str, *, base_url: str, source_code: str = "ojk_press", max_items: int = MAX_LIST_ITEMS
) -> list[RawItem]:
    """OJK "Siaran Pers" list: title, absolute URL, description and date of each release."""
    return parse_press_list(
        html_text, base_url=base_url, layout=OJK_LAYOUT, source_code=source_code, max_items=max_items
    )
