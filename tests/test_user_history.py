"""Tests for persistent DynamoDB UsersTable profile & search history endpoints (/me, /me/history)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _FakeUsersTable:
    def __init__(self):
        self.items = {}

    def get_item(self, Key):
        it = self.items.get(Key["userId"])
        return {"Item": dict(it)} if it else {}

    def put_item(self, Item):
        self.items[Item["userId"]] = dict(Item)

    def update_item(self, Key, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues):
        uid = Key["userId"]
        row = self.items.setdefault(uid, {"userId": uid})
        # Simple SET parser for test verification
        body = UpdateExpression.replace("SET ", "")
        for part in body.split(","):
            lhs, rhs = [x.strip() for x in part.split("=", 1)]
            attr = ExpressionAttributeNames[lhs]
            row[attr] = ExpressionAttributeValues[rhs]


def _authed_event(method, path, body=None, user_id="user-sub-1", email="aditya@example.com"):
    return {
        "rawPath": path,
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id, "email": email}}},
        },
        "pathParameters": {},
        "body": json.dumps(body) if body is not None else None,
    }


def test_user_profile_upsert_update_and_history_lifecycle(monkeypatch):
    import tripapi.app as api

    fake_users = _FakeUsersTable()
    monkeypatch.setattr(api, "USERS", fake_users)
    monkeypatch.setattr(api, "_query_user_trips", lambda uid: [{"tripId": "t1", "status": "ENDED", "originEpoch": 100}])

    # 1. GET /me auto-creates user profile in UsersTable
    res = api.handler(_authed_event("GET", "/me"), None)
    assert res["statusCode"] == 200
    data = json.loads(res["body"])
    assert data["profile"]["userId"] == "user-sub-1"
    assert data["profile"]["email"] == "aditya@example.com"
    assert data["profile"]["displayName"] == "aditya"
    assert len(data["trips"]) == 1

    # 2. PATCH /me updates displayName & defaultPace in UsersTable
    res2 = api.handler(_authed_event("PATCH", "/me", {"displayName": "Aditya Jakhar", "defaultPace": "slow"}), None)
    assert res2["statusCode"] == 200
    assert json.loads(res2["body"])["profile"]["displayName"] == "Aditya Jakhar"
    assert fake_users.items["user-sub-1"]["defaultPace"] == "slow"

    # 3. POST /me/history records & deduplicates searches
    entry = {"kind": "journey", "mode": "live", "leg1Train": "12424", "transferStn": "CNB", "leg2Train": "12310", "destStn": "RJPB"}
    api.handler(_authed_event("POST", "/me/history", entry), None)
    res3 = api.handler(_authed_event("POST", "/me/history", entry), None)
    assert res3["statusCode"] == 200
    hist = json.loads(res3["body"])["searchHistory"]
    assert len(hist) == 1
    assert hist[0]["leg1Train"] == "12424"

    # 4. DELETE /me/history clears search history cleanly
    res4 = api.handler(_authed_event("DELETE", "/me/history"), None)
    assert res4["statusCode"] == 200
    assert json.loads(res4["body"])["searchHistory"] == []
    assert fake_users.items["user-sub-1"]["searchHistory"] == []
