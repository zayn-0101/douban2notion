from email.message import Message
import io
import unittest
from urllib.error import HTTPError
from douban2notion.public_preview import sample, PreviewError

class Connection:
    def __init__(self, body=None, error=None):
        self.body = body
        self.error = error
        self.calls = []
    def open(self, url, timeout):
        self.calls.append(url)
        if self.error:
            raise HTTPError(url, self.error, "denied", {}, None)
        box = io.BytesIO(self.body.encode())
        box.headers = Message()
        box.headers["Content-Type"] = "text/html; charset=utf-8"
        return box

class PublicPreview(unittest.TestCase):
    def test_book_and_movie_samples(self):
        for kind, label in (("book", "读过"), ("movie", "看过")):
            c = Connection(f'<h1>{label}</h1><a href="/subject/12/">work</a>'
                           '<a href="https://example.com/subject/34/">other site</a>')
            self.assertEqual(sample(kind, "example", c), {"12"})
            self.assertEqual(c.calls, [f"https://{kind}.douban.com/people/example/collect"])
    def test_denial_redirect_and_limit_stop_without_retry(self):
        for status in (302, 403, 429):
            c = Connection(error=status)
            with self.assertRaises(PreviewError):
                sample("book", "example", c)
            self.assertEqual(len(c.calls), 1)
    def test_login_or_missing_records_do_not_pass(self):
        for body in ('<h1>请登录</h1><a href="/subject/12/">recommendation</a>', '<h1>读过</h1>'):
            with self.assertRaises(PreviewError):
                sample("book", "example", Connection(body))
    def test_username_cannot_change_destination(self):
        c = Connection()
        for name in ("..", "../login", "abc?x"):
            with self.assertRaises(PreviewError):
                sample("book", name, c)
        self.assertEqual(c.calls, [])
