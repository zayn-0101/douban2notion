"""Read-only Douban-to-Notion verification. No sync or publication entry point."""
import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

KINDS = {
    "book": ("书架", "书名", "book.douban.com", "NOTION_BOOK_URL", "BOOK_NOTION_TOKEN"),
    "movie": ("电影", "电影名", "movie.douban.com", "NOTION_MOVIE_URL", "MOVIE_NOTION_TOKEN"),
}
STATUSES = ("mark", "doing", "done")
MAX_PAGES = 200
PAGE_SIZE = 50
MAX_BYTES = 4 * 1024 * 1024
UUID = re.compile(r"^[0-9a-fA-F]{32}$|^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
USER = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
SUBJECT = re.compile(r"^/subject/([0-9]{1,20})/?$")
ID_SUFFIX = re.compile(r"(?:^|[-/])([0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})/?$")

class PreviewError(Exception):
    """Only constant, public-safe messages are raised with this type."""

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def opener():
    return urllib.request.build_opener(NoRedirect())

def get_json(connection, url, headers, label, body=None):
    payload = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=payload, headers=headers)
    try:
        with connection.open(req, timeout=12) as response:
            if str(response.headers.get("Content-Type", "")).split(";", 1)[0].strip() != "application/json":
                raise PreviewError(f"{label} returned a non-JSON response; stopped.")
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise PreviewError(f"{label} response exceeded the safety limit; stopped.")
            result = json.loads(raw)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise PreviewError(f"{label} returned HTTP {exc.code}; stopped.") from None
    except (urllib.error.URLError, OSError, UnicodeError, ValueError):
        raise PreviewError(f"{label} request or JSON decoding failed; stopped.") from None
    if not isinstance(result, dict) or result.get("object") == "error":
        raise PreviewError(f"{label} returned an unexpected response; stopped.")
    return result

def uuid(value):
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise PreviewError("Invalid Notion object identifier; stopped.")
    return value.replace("-", "").lower()

def page_id(value):
    if not value:
        raise PreviewError("Notion page secret is missing; stopped.")
    if UUID.fullmatch(value):
        return uuid(value)
    part = urllib.parse.urlsplit(value)
    if part.scheme != "https" or part.hostname not in ("www.notion.so", "notion.so", "app.notion.com"):
        raise PreviewError("Configured Notion page is not a supported official URL; stopped.")
    match = ID_SUFFIX.search(part.path)
    if not match:
        raise PreviewError("Configured Notion page URL has no page identifier; stopped.")
    return uuid(match.group(1))

def slug(kind, value):
    if not isinstance(value, str):
        raise PreviewError("A collection link did not match the expected format; stopped.")
    parsed = urllib.parse.urlsplit(value)
    hit = SUBJECT.fullmatch(parsed.path)
    if parsed.scheme not in ("https", "http") or parsed.hostname != KINDS[kind][2] or not hit:
        raise PreviewError("A collection link did not match the expected format; stopped.")
    return hit.group(1)

def relation_ids(notion, endpoint, post=False):
    cursor, seen = None, set()
    for _ in range(MAX_PAGES):
        parameters = {"page_size": 100}
        if cursor:
            parameters["start_cursor"] = cursor
        result = notion(endpoint, parameters, post)
        status = result.get("request_status")
        if status is not None and (not isinstance(status, dict) or status.get("type") != "complete"):
            raise PreviewError("Notion reported an incomplete result; stopped.")
        rows = result.get("results")
        if not isinstance(rows, list) or not isinstance(result.get("has_more"), bool):
            raise PreviewError("Notion returned invalid pagination; stopped.")
        yield from rows
        if not result["has_more"]:
            return
        cursor = result.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise PreviewError("Notion pagination did not advance; stopped.")
        seen.add(cursor)
    raise PreviewError("Notion pagination exceeded the safety limit; stopped.")

def database_at(notion, page, title):
    stack, seen, matching = [page], set(), set()
    while stack:
        obj = stack.pop()
        if obj in seen or len(seen) >= MAX_PAGES:
            raise PreviewError("Notion page traversal exceeded the safety limit; stopped.")
        seen.add(obj)
        for row in relation_ids(notion, f"/blocks/{obj}/children"):
            if not isinstance(row, dict):
                raise PreviewError("Notion returned an invalid block; stopped.")
            t = row.get("type")
            if t == "child_database" and row.get(t, {}).get("title") == title:
                matching.add(uuid(row.get("id")))
            elif t in ("column_list", "column", "toggle", "heading_1", "heading_2", "heading_3", "synced_block") and row.get("has_children") is True:
                stack.append(uuid(row.get("id")))
    if len(matching) != 1:
        raise PreviewError("Expected exactly one matching inline Notion database; stopped.")
    return matching.pop()

def existing_ids(notion, page, kind):
    database_title, row_title = KINDS[kind][:2]
    database = notion(f"/databases/{database_at(notion, page, database_title)}")
    sources = database.get("data_sources")
    if not isinstance(sources, list) or len(sources) != 1:
        raise PreviewError("Expected one Notion data source; stopped.")
    source = uuid(sources[0].get("id"))
    meta = notion(f"/data_sources/{source}")
    props = meta.get("properties")
    if not isinstance(props, dict) or props.get(row_title, {}).get("type") != "title" or props.get("豆瓣链接", {}).get("type") != "url":
        raise PreviewError("The Notion schema does not match the collection; stopped.")
    prop_id = props["豆瓣链接"].get("id")
    if not isinstance(prop_id, str) or not prop_id:
        raise PreviewError("Notion collection link property has no identifier; stopped.")
    query = urllib.parse.urlencode({"filter_properties": urllib.parse.unquote(prop_id)})
    ids = set()
    for row in relation_ids(notion, f"/data_sources/{source}/query?{query}", post=True):
        link = row.get("properties", {}).get("豆瓣链接")
        if not isinstance(link, dict) or link.get("type") != "url" or "url" not in link:
            raise PreviewError("A Notion row lacked its validated collection link field; stopped.")
        if link["url"]:
            ids.add(slug(kind, link["url"]))
    return ids

def douban_ids(douban, kind):
    ids = set()
    for status in STATUSES:
        seen, source_total = set(), None
        for page in range(MAX_PAGES):
            data = douban(kind, status, page * PAGE_SIZE)
            rows = data.get("interests")
            total = data.get("total")
            if (not isinstance(rows, list) or len(rows) > PAGE_SIZE
                    or type(total) is not int or total < 0 or total > MAX_PAGES * PAGE_SIZE
                    or (source_total is not None and total != source_total)):
                raise PreviewError("Douban returned inconsistent collection pagination; stopped.")
            source_total = total
            for row in rows:
                subject = row.get("subject") if isinstance(row, dict) else None
                if not isinstance(subject, dict):
                    raise PreviewError("Douban returned an invalid collection record; stopped.")
                item_id = slug(kind, subject.get("url"))
                if item_id in seen or item_id in ids:
                    raise PreviewError("Douban returned duplicated collection records; stopped.")
                seen.add(item_id)
            if len(seen) == source_total:
                break
            if len(seen) > source_total or len(rows) != PAGE_SIZE:
                raise PreviewError("Douban collection ended before the reported total; stopped.")
        else:
            raise PreviewError("Douban collection exceeded the pagination limit; stopped.")
        ids.update(seen)
    return ids

def run(kind, env, connection):
    _, _, _, page_key, token_key = KINDS[kind]
    user = env.get("DOUBAN_NAME", "")
    token = env.get("AUTH_TOKEN", "")
    ntoken = env.get(token_key) or env.get("NOTION_TOKEN")
    key = env.get("DOUBAN_API_KEY")
    if not USER.fullmatch(user) or not token or not ntoken:
        raise PreviewError("Douban account or authorization or Notion integration secret is missing; stopped.")
    page = page_id(env.get(page_key))
    notion_headers = {"Authorization": f"Bearer {ntoken}", "Content-Type": "application/json",
                      "Notion-Version": "2026-12-01"}
    douban_headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    def notion(endpoint, args=None, post=False):
        url = "https://api.notion.com/v1" + endpoint
        if args and not post:
            url += "?" + urllib.parse.urlencode(args)
        return get_json(connection, url, notion_headers, "Notion", args if post else None)
    def douban(k, status, start):
        query = {"type": k, "status": status, "count": PAGE_SIZE, "start": start}
        if key:
            query["apiKey"] = key
        url = f"https://frodo.douban.com/api/v2/user/{user}/interests?" + urllib.parse.urlencode(query)
        return get_json(connection, url, douban_headers, "Douban")
    wanted = douban_ids(douban, kind)
    known = existing_ids(notion, page, kind)
    return wanted - known

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=tuple(KINDS))
    args = parser.parse_args(argv)
    try:
        run(args.kind, os.environ, opener())
    except PreviewError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit("Read-only preview failed safely; no data or credentials were logged.") from None
    print("Read-only preview passed. No data was written or published.")

if __name__ == "__main__":
    main()
