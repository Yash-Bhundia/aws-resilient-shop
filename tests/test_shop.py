"""Checks the shop works, and that losing a server or the database is handled."""
import pytest
from sqlalchemy.exc import OperationalError

import shop


@pytest.fixture
def database(tmp_path):
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture
def client(database):
    return shop.create_app(database).test_client()


def test_home_shows_every_product(client):
    page = client.get("/").text
    for product in shop.STARTING_PRODUCTS:
        assert product["name"] in page


def test_basket_adds_up(client):
    client.post("/basket/add/1")
    client.post("/basket/add/1")
    client.post("/basket/add/2")
    page = client.get("/basket").text
    assert "£17.00" in page  # 2 mugs
    assert "£23.00" in page  # 2 mugs and a notebook


def test_item_can_be_removed(client):
    client.post("/basket/add/1")
    client.post("/basket/remove/1")
    assert "Your basket is empty" in client.get("/basket").text


def test_quantity_is_limited(client):
    for _ in range(shop.MAX_QUANTITY + 1):
        client.post("/basket/add/1")
    assert f"Basket ({shop.MAX_QUANTITY})" in client.get("/basket").text


def test_unknown_product_is_rejected(client):
    assert client.post("/basket/add/999").status_code == 404


def test_checkout_saves_the_order_and_empties_the_basket(client):
    client.post("/basket/add/3")
    page = client.post("/checkout", follow_redirects=True).text
    assert "£24.00" in page
    assert "1 saved in the database" in page
    assert "Basket (0)" in page


def test_empty_basket_cannot_be_ordered(client):
    client.post("/checkout")
    assert "No orders yet" in client.get("/orders").text


def test_another_server_can_take_over(database, monkeypatch):
    """A customer starts on server A, it fails, and server B finishes the order."""
    monkeypatch.setenv("SERVER_ID", "server-a")
    server_a = shop.create_app(database).test_client()
    monkeypatch.setenv("SERVER_ID", "server-b")
    server_b = shop.create_app(database).test_client()

    server_a.post("/basket/add/1")
    cookie = server_a.get_cookie("session").value

    server_b.set_cookie("session", cookie)
    assert "Stoneware mug" in server_b.get("/basket").text
    assert "server-b" in server_b.post("/checkout", follow_redirects=True).text


def test_edited_basket_cookie_is_ignored(client):
    client.post("/basket/add/1")
    client.set_cookie("session", "x" + client.get_cookie("session").value)
    assert "Your basket is empty" in client.get("/basket").text


def test_database_failure_shows_a_friendly_page_but_stays_healthy(database, monkeypatch):
    engines = []
    real_create_engine = shop.create_engine

    def remember_engine(*args, **kwargs):
        engines.append(real_create_engine(*args, **kwargs))
        return engines[-1]

    monkeypatch.setattr(shop, "create_engine", remember_engine)
    client = shop.create_app(database).test_client()

    def fail(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("database is down"))

    monkeypatch.setattr(engines[0], "connect", fail)

    response = client.get("/")
    assert response.status_code == 503
    assert "Your basket is safe" in response.text
    assert client.get("/health").status_code == 200


def test_shared_database_needs_a_secret_key(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        shop.create_app("postgresql://example")
