"""A small online shop, built so that losing a server doesn't lose anything.

Servers keep nothing themselves: baskets live in the customer's browser and
orders live in the database, so any server can handle any request.
"""
import datetime
import os
import secrets
import time

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from sqlalchemy import (
    Column, DateTime, ForeignKey, Integer, MetaData, String, Table, create_engine, func, select,
)
from sqlalchemy.exc import DBAPIError

LOCAL_DATABASE = "sqlite:///shop.db"
MAX_QUANTITY = 10

metadata = MetaData()

products = Table(
    "products", metadata,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("name", String(100), nullable=False),
    Column("description", String(200), nullable=False),
    Column("picture", String(10), nullable=False),
    Column("price", Integer, nullable=False),  # In pence, to avoid rounding errors
)

orders = Table(
    "orders", metadata,
    Column("id", String(12), primary_key=True),
    Column("created_at", DateTime, nullable=False),
    Column("total", Integer, nullable=False),
    Column("served_by", String(100), nullable=False),
)

order_items = Table(
    "order_items", metadata,
    Column("order_id", ForeignKey("orders.id"), primary_key=True),
    Column("product_id", ForeignKey("products.id"), primary_key=True),
    Column("quantity", Integer, nullable=False),
    Column("price", Integer, nullable=False),  # The price when it was ordered
)

STARTING_PRODUCTS = [
    {"id": 1, "name": "Stoneware mug", "description": "Holds a proper amount of tea.", "picture": "☕", "price": 850},
    {"id": 2, "name": "Dotted notebook", "description": "160 pages that lie flat.", "picture": "📓", "price": 600},
    {"id": 3, "name": "Desk lamp", "description": "Warm light, three brightness levels.", "picture": "💡", "price": 2400},
    {"id": 4, "name": "Everyday backpack", "description": "Fits a laptop and your lunch.", "picture": "🎒", "price": 3800},
    {"id": 5, "name": "Potted plant", "description": "Very hard to kill.", "picture": "🪴", "price": 1200},
    {"id": 6, "name": "Headphones", "description": "30 hours on one charge.", "picture": "🎧", "price": 4500},
]


def set_up_database(engine, attempts=5, wait=2):
    """Creates the tables and products if they're missing.

    Tries again on errors, because the database may still be starting, or
    another server may be doing the same thing at the same moment.
    """
    for attempt in range(1, attempts + 1):
        try:
            with engine.begin() as db:
                metadata.create_all(db)
                existing = set(db.scalars(select(products.c.id)))
                missing = [item for item in STARTING_PRODUCTS if item["id"] not in existing]
                if missing:
                    db.execute(products.insert(), missing)
            return
        except DBAPIError:
            if attempt == attempts:
                raise
            time.sleep(wait)


def create_app(database_url=None):
    database_url = database_url or os.environ.get("DATABASE_URL", LOCAL_DATABASE)
    is_local = database_url.startswith("sqlite")

    # Signs the basket cookie so customers can't edit it. Every server needs the same key.
    secret_key = os.environ.get("SECRET_KEY")
    if not secret_key:
        if not is_local:
            raise RuntimeError("SECRET_KEY must be set when using a shared database")
        secret_key = "only-for-running-on-a-laptop"

    server = os.environ.get("SERVER_ID", "laptop")
    zone = os.environ.get("SERVER_ZONE", "local")

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )

    # Checks each connection first, so the shop reconnects after a database failover
    engine = create_engine(database_url, pool_pre_ping=True)
    set_up_database(engine)

    def read_basket():
        """The basket with current names and prices, and its total."""
        basket = session.get("basket", {})
        if not basket:
            return [], 0
        ids = [int(product_id) for product_id in basket]
        with engine.connect() as db:
            rows = db.execute(select(products).where(products.c.id.in_(ids)).order_by(products.c.id)).all()
        lines = [{"product": row, "quantity": basket[str(row.id)], "cost": row.price * basket[str(row.id)]} for row in rows]
        return lines, sum(line["cost"] for line in lines)

    @app.template_filter("pounds")
    def pounds(pence):
        return f"£{pence / 100:,.2f}"

    @app.context_processor
    def shared_values():
        return {
            "server": server,
            "zone": zone,
            "basket_count": sum(session.get("basket", {}).values()),
        }

    @app.after_request
    def add_headers(response):
        response.headers["X-Served-By"] = f"{server} {zone}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def home():
        with engine.connect() as db:
            items = db.execute(select(products).order_by(products.c.id)).all()
        return render_template("home.html", products=items)

    @app.get("/basket")
    def basket():
        lines, total = read_basket()
        return render_template("basket.html", lines=lines, total=total)

    @app.post("/basket/add/<int:product_id>")
    def add_to_basket(product_id):
        with engine.connect() as db:
            product = db.execute(select(products).where(products.c.id == product_id)).first()
        if product is None:
            abort(404)

        contents = dict(session.get("basket", {}))
        quantity = contents.get(str(product_id), 0)
        if quantity >= MAX_QUANTITY:
            flash(f"You can order up to {MAX_QUANTITY} of each item.")
        else:
            contents[str(product_id)] = quantity + 1
            session["basket"] = contents
            flash(f"{product.name} added to your basket.")
        return redirect(url_for("home"))

    @app.post("/basket/remove/<int:product_id>")
    def remove_from_basket(product_id):
        contents = dict(session.get("basket", {}))
        contents.pop(str(product_id), None)
        session["basket"] = contents
        return redirect(url_for("basket"))

    @app.post("/checkout")
    def checkout():
        lines, total = read_basket()
        if not lines:
            flash("Your basket is empty.")
            return redirect(url_for("basket"))

        order_id = secrets.token_hex(4).upper()
        # Saved together: either the whole order is stored or none of it
        with engine.begin() as db:
            db.execute(orders.insert().values(
                id=order_id,
                created_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
                total=total,
                served_by=f"{server} ({zone})",
            ))
            db.execute(order_items.insert(), [
                {"order_id": order_id, "product_id": line["product"].id, "quantity": line["quantity"], "price": line["product"].price}
                for line in lines
            ])
        session["basket"] = {}
        flash(f"Order {order_id} saved. This is a demo, so nothing was charged.")
        return redirect(url_for("order_list"))

    @app.get("/orders")
    def order_list():
        with engine.connect() as db:
            count = db.scalar(select(func.count()).select_from(orders))
            recent = db.execute(select(orders).order_by(orders.c.created_at.desc()).limit(10)).all()
        return render_template("orders.html", orders=recent, count=count)

    @app.get("/health")
    def health():
        # Doesn't check the database on purpose. If it did, a database problem would
        # make every server look broken, and AWS would replace them all for nothing.
        return {"status": "ok", "server": server, "zone": zone}

    @app.errorhandler(DBAPIError)
    def database_problem(error):
        app.logger.error("Database error: %s", error.orig)
        message = "We can't reach our database right now. Your basket is safe, so please try again in a moment."
        return render_template("error.html", title="Back in a moment", message=message), 503

    @app.errorhandler(404)
    def not_found(error):
        return render_template("error.html", title="Page not found", message="We couldn't find that page."), 404

    return app
