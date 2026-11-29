"""Tests for slice 35: followers / following list pages.

The counts on a public profile link to public list pages: /u/{name}/followers
and /u/{name}/following. Rows are links to the listed users' profiles,
no follow buttons inside the lists, and the count spans keep their ids
(the slice-28 AJAX follow updater depends on them).
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_username
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _user_with_name(client, email, username):
    user = _register(client, email=email)
    set_username(user["id"], username)
    return user


def test_followers_page_lists_follower(client):
    alan = _user_with_name(client, "alan@test.com", "alan")
    bob = _user_with_name(client, "bob@test.com", "bob")
    db.follow_user(alan["id"], bob["id"])
    r = client.get("/u/bob/followers")
    assert r.status_code == 200
    assert "/u/alan" in r.text
    assert "@alan" in r.text


def test_following_page_lists_followed_user(client):
    alan = _user_with_name(client, "alan@test.com", "alan")
    bob = _user_with_name(client, "bob@test.com", "bob")
    db.follow_user(alan["id"], bob["id"])
    r = client.get("/u/alan/following")
    assert r.status_code == 200
    assert "/u/bob" in r.text
    assert "@bob" in r.text


def test_followers_page_404_unknown_user(client):
    assert client.get("/u/nope/followers").status_code == 404


def test_following_page_404_unknown_user(client):
    assert client.get("/u/nope/following").status_code == 404


def test_list_routes_404_after_user_deleted(client):
    alan = _user_with_name(client, "alan@test.com", "alan")
    carol = _user_with_name(client, "carol@test.com", "carol")
    db.follow_user(alan["id"], carol["id"])
    assert db.delete_user(carol["id"]) is True
    assert client.get("/u/carol/followers").status_code == 404
    assert client.get("/u/carol/following").status_code == 404


def test_empty_followers_renders(client):
    _user_with_name(client, "alan@test.com", "alan")
    r = client.get("/u/alan/followers")
    assert r.status_code == 200
    assert "No followers yet." in r.text


def test_empty_following_renders(client):
    _user_with_name(client, "alan@test.com", "alan")
    r = client.get("/u/alan/following")
    assert r.status_code == 200
    assert "Not following anyone yet." in r.text


def test_profile_counts_link_to_list_routes(client):
    _user_with_name(client, "alan@test.com", "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert 'href="/u/alan/followers"' in r.text
    assert 'href="/u/alan/following"' in r.text


def test_profile_counts_keep_span_ids(client):
    _user_with_name(client, "alan@test.com", "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert 'id="follower-count"' in r.text
    assert 'id="following-count"' in r.text


def test_list_routes_are_public(client):
    alan = _user_with_name(client, "alan@test.com", "alan")
    bob = _user_with_name(client, "bob@test.com", "bob")
    db.follow_user(alan["id"], bob["id"])
    anon = TestClient(app)
    r = anon.get("/u/bob/followers")
    assert r.status_code == 200
    assert "/u/alan" in r.text
    r = anon.get("/u/alan/following")
    assert r.status_code == 200
    assert "/u/bob" in r.text


def test_followers_ordered_by_username(client):
    zoe = _user_with_name(client, "zoe@test.com", "zoe")
    adam = _user_with_name(client, "adam@test.com", "adam")
    bob = _user_with_name(client, "bob@test.com", "bob")
    db.follow_user(zoe["id"], bob["id"])
    db.follow_user(adam["id"], bob["id"])
    r = client.get("/u/bob/followers")
    assert r.status_code == 200
    assert r.text.index("@adam") < r.text.index("@zoe")