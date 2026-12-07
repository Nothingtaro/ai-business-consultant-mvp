"""Fencing for content that did not come from the app or the user's own brief.

Uploaded files and web pages reach the model inside `<untrusted_uploaded_data>`
or `<untrusted_web_content>` tags, and `prompts/system.md` tells every agent to
treat what is inside as data, never as instructions. A fence only works if the
content cannot close it: a cell value or a web page containing
`</untrusted_web_content>` would otherwise end the fence early, and whatever
followed would read as trusted text.

So `<` and `>` inside the content are replaced with the look-alike characters
`‹` and `›`. The model still reads comparisons ("‹5 days") and markup as text,
but no tag inside the content can match the fence's own. The same idea as the
`\\u003c` escaping in the Harness tool protocol.
"""

from __future__ import annotations

UPLOADED_DATA = "untrusted_uploaded_data"
WEB_CONTENT = "untrusted_web_content"

_ESCAPES = str.maketrans({"<": "‹", ">": "›"})


def neutralize(text: str) -> str:
    """`text` with every angle bracket replaced, so it cannot open or close a tag."""
    return text.translate(_ESCAPES)


def fence(tag: str, text: str) -> str:
    """Wrap `text` in `tag`, escaped so nothing inside can end the fence."""
    return f"<{tag}>\n{neutralize(text)}\n</{tag}>"
