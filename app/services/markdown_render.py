"""Markdown → sanitized HTML (issue bodies and docs may come from remote sites)."""

_ATTRS = {
    "a": {"href", "title"},
    "img": {"src", "alt", "title", "width", "height"},
    "td": {"align"},
    "th": {"align"},
    "code": {"class"},
}


def render_markdown(text: str) -> str:
    # loaded on first use (about 2 MB): only a Markdown preview and the mails need it
    import markdown
    import nh3
    html = markdown.markdown(text, extensions=["fenced_code", "tables"])
    return nh3.clean(html, attributes=_ATTRS, url_schemes={"http", "https", "mailto", "data"})
