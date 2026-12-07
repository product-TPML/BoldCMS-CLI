"""FakeCms: records calls, returns canned JSON by (method, path-prefix)."""
import copy


class FakeCms:
    base = "https://dh-sandbox.quintype.com"

    def __init__(self):
        self.calls = []
        self.routes = []   # (method, path_prefix, callable|value)

    def on(self, method, prefix, resp):
        self.routes.append((method, prefix, resp))
        return self

    def request(self, method, path, **kw):
        self.calls.append((method, path, kw))
        for m, p, r in reversed(self.routes):
            if m == method and path.startswith(p):
                v = r(path, kw) if callable(r) else r
                return copy.deepcopy(v)
        raise AssertionError(f"unexpected {method} {path}")

    def check_write(self, method, path, write=None):
        pass

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.request("POST", path, json=json, **kw)

    def writes(self):
        return [c for c in self.calls if c[0] != "GET" and c[1] != "/api/workspace"]


def story(status="draft", first_published=None, **kw):
    s = {"id": "s1", "status": status, "story-version-id": "v1", "headline": "H", "version": 1,
         "story-template": "text", "first-published-at": first_published,
         "tree": [{"content-id": "c1", "content-type": "card"}],
         "cards": {"c1": {"id": "c1", "content-id": "c1", "tree": ["e1", "e2", "e3"]}},
         "story-elements": {
             "e1": {"id": "e1", "type": "text", "subtype": None, "text": "<p>one</p>"},
             "e2": {"id": "e2", "type": "image", "image": {"url": "http://i/x.jpg", "caption": "cap"}},
             "e3": {"id": "e3", "type": "text", "subtype": None, "text": "<p>two</p>"}}}
    s.update(kw)
    return s
