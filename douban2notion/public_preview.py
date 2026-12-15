"""Credential-free public sample; no login, crawling, or Notion writes."""
import argparse
from html.parser import HTMLParser
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin

from .preview import (KINDS, USER, MAX_BYTES, PreviewError, existing_ids, get_json,
                      opener, page_id, slug)

class Collection(HTMLParser):
    def __init__(self, url, kind):
        super().__init__()
        self.url = url
        self.kind = kind
        self.in_heading = False
        self.heading = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        if tag == "h1":
            self.in_heading = True
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                try:
                    self.ids.add(slug(self.kind, urljoin(self.url, href)))
                except (ValueError, PreviewError):
                    pass

    def handle_endtag(self, tag):
        if tag == "h1":
            self.in_heading = False

    def handle_data(self, data):
        if self.in_heading:
            self.heading.append(data)

def sample(kind, user, connection):
    if not USER.fullmatch(user) or user in {".", ".."}:
        raise PreviewError("Douban username configuration is missing or invalid.")
    url = f"https://{KINDS[kind][2]}/people/{user}/collect"
    try:
        with connection.open(url, timeout=12) as response:
            if response.headers.get_content_type() != "text/html":
                raise PreviewError("Douban did not return a public list page.")
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise PreviewError("Douban public page exceeded the size limit.")
            parser = Collection(url, kind)
            parser.feed(body.decode(response.headers.get_content_charset() or "utf-8"))
            parser.close()
    except HTTPError as exc:
        exc.close()
        raise PreviewError(f"Douban public page returned HTTP {exc.code}; stopped without retry.") from None
    except (URLError, OSError, ValueError, LookupError):
        raise PreviewError("Douban public page could not be read; stopped without retry.") from None
    heading = "".join(parser.heading)
    mark = "读过" if kind == "book" else "看过"
    if mark not in heading or not parser.ids:
        raise PreviewError("Could not confirm visible collection entries on the public page.")
    return parser.ids

def notion_ids(kind, env, connection):
    *_, page_key, token_key = KINDS[kind]
    token = env.get(token_key) or env.get("NOTION_TOKEN")
    if not token:
        raise PreviewError("Existing Notion integration configuration is missing.")
    page = page_id(env.get(page_key))
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Notion-Version": "2026-12-01"}

    def read(endpoint, args=None, post=False):
        url = "https://api.notion.com/v1" + endpoint
        if args and not post:
            url += "?" + urlencode(args)
        return get_json(connection, url, headers, "Notion", args if post else None)

    return existing_ids(read, page, kind)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=tuple(KINDS))
    kind = p.parse_args().kind
    ok = True
    for name, fn in (("Douban public list sample", lambda: sample(kind, os.environ.get("DOUBAN_NAME",""), opener())),
                     ("Notion read-only verification", lambda: notion_ids(kind, os.environ, opener()))):
        try:
            fn()
        except PreviewError as exc:
            print(str(exc))
            ok = False
        except Exception:
            print(f"{name} could not be verified safely.")
            ok = False
        else:
            print(f"{name} passed.")
    return 0 if ok else 1

if __name__ == "__main__":
    raise SystemExit(main())
