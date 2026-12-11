import contextlib
import io
import json
import os
import unittest
import urllib.error
import urllib.parse
from unittest.mock import patch

from douban2notion import preview as p

PAGE, DATABASE, SOURCE = ("a" * 32, "b" * 32, "c" * 32)

class Resp(io.BytesIO):
    headers = {"Content-Type":"application/json; charset=utf-8"}
    def __init__(self, obj):
        super().__init__(json.dumps(obj).encode())

class Connection:
    def __init__(self, kind):
        self.kind = kind
        self.requests = []
        self.douban_status = None
        self.double_cursor = False
        self.private = "PRIVATE-REVIEW-TITLE"
    def open(self, req, timeout):
        data = urllib.parse.urlsplit(req.full_url)
        path = data.path
        query = urllib.parse.parse_qs(data.query)
        method = req.get_method()
        self.requests.append((data.hostname, method, path))
        assert timeout == 12
        expected_title, row_title, domain, _, _ = p.KINDS[self.kind]
        if data.hostname == "frodo.douban.com":
            assert method == "GET" and path == "/api/v2/user/test-owner/interests"
            assert req.headers["Authorization"] == "Bearer test-token"
            assert "Referer" not in req.headers
            if self.douban_status:
                raise urllib.error.HTTPError(req.full_url, self.douban_status, "private", {}, io.BytesIO(self.private.encode()))
            rows = [{"subject":{"title":self.private, "url":f"https://{domain}/subject/{i}/"}}
                    for i in ("101", "102")] if query["status"] == ["done"] else []
            return Resp({"interests":rows,"total":len(rows)})
        assert data.hostname == "api.notion.com"
        assert req.headers["Authorization"] == "Bearer notion-token"
        if method == "GET":
            if path == f"/v1/blocks/{PAGE}/children":
                return Resp({"results":[{"type":"child_database","id":DATABASE,"child_database":{"title":expected_title}}],"has_more":False})
            if path == f"/v1/databases/{DATABASE}":
                return Resp({"data_sources":[{"id":SOURCE}]})
            assert path == f"/v1/data_sources/{SOURCE}"
            return Resp({"properties":{row_title:{"id":"title","type":"title"},"豆瓣链接":{"id":"link","type":"url"}}})
        assert method == "POST" and path == f"/v1/data_sources/{SOURCE}/query"
        assert query == {"filter_properties":["link"]}
        body = json.loads(req.data)
        rows = [{"properties":{"豆瓣链接":{"type":"url","url":f"https://{domain}/subject/101/"},
                               "短评":self.private}}]
        if self.double_cursor:
            return Resp({"results":rows,"has_more":True,"next_cursor":"same"})
        assert body == {"page_size":100}
        return Resp({"results":rows,"has_more":False})

def env(kind):
    _, _, _, page_key, token_key = p.KINDS[kind]
    return {page_key:f"https://app.notion.com/p/{PAGE}?pvs=204",
            token_key:"notion-token","DOUBAN_NAME":"test-owner","AUTH_TOKEN":"test-token"}

class PreviewTests(unittest.TestCase):
    def test_book_and_movie_writable_methods_absent(self):
        for kind in p.KINDS:
            with self.subTest(kind=kind):
                transport = Connection(kind)
                self.assertEqual(p.run(kind,env(kind),transport), {"102"})
                self.assertEqual(len(transport.requests), 7)
                self.assertTrue(all(method=="GET" or
                                    (hostname=="api.notion.com" and path.endswith("/query"))
                                    for hostname,method,path in transport.requests))

    def test_provider_denial_is_redacted_and_cannot_reach_notion(self):
        for status in (301,401,403,429):
            transport = Connection("movie")
            transport.douban_status=status
            with self.assertRaisesRegex(p.PreviewError,f"^Douban returned HTTP {status}; stopped.$"):
                p.run("movie",env("movie"),transport)
            self.assertEqual(len(transport.requests),1)

    def test_refuse_unknown_target_and_duplicate_book(self):
        transport = Connection("book")
        e = env("book")
        e["NOTION_BOOK_URL"] = f"https://invalid.example/{PAGE}"
        with self.assertRaisesRegex(p.PreviewError, "supported official URL"):
            p.run("book",e,transport)
        self.assertEqual(transport.requests,[])
        rec = {"subject":{"url":"https://book.douban.com/subject/12/"}}
        with self.assertRaisesRegex(p.PreviewError,"duplicated"):
            p.douban_ids(lambda *args: {"total":2,"interests":[rec,rec]}, "book")

    def test_notions_cursor_loop_is_bounded(self):
        transport=Connection("movie")
        transport.double_cursor=True
        with self.assertRaisesRegex(p.PreviewError, "did not advance"):
            p.run("movie",env("movie"),transport)
        self.assertEqual(len(transport.requests),8)

    def test_notion_service_result_limit_fails_closed(self):
        def incomplete(*args):
            return {"results":[], "has_more":False, "request_status":{"type":"incomplete"}}
        with self.assertRaisesRegex(p.PreviewError,"incomplete result"):
            list(p.relation_ids(incomplete, "/data_sources/test/query", post=True))

    def test_incomplete_source_is_not_mistaken_for_success(self):
        with self.assertRaisesRegex(p.PreviewError,"ended before"):
            p.douban_ids(lambda *args: {"interests":[],"total":5}, "book")
        with self.assertRaisesRegex(p.PreviewError,"inconsistent"):
            p.douban_ids(lambda *args: {"interests":[]}, "book")

    def test_cli_success_and_error_log_nothing_about_account(self):
        out = io.StringIO()
        with patch.dict(os.environ,env("movie"),clear=True), patch.object(p,"opener",return_value=Connection("movie")), contextlib.redirect_stdout(out):
            p.main(["movie"])
        self.assertEqual(out.getvalue(),"Read-only preview passed. No data was written or published.\n")
        with patch.object(p,"run",side_effect=ValueError("PRIVATE-REVIEW-TITLE")), self.assertRaises(SystemExit) as caught:
            p.main(["movie"])
        self.assertNotIn("PRIVATE-REVIEW-TITLE",str(caught.exception))
