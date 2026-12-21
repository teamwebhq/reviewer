"""A deliberately small app used to exercise sandboxes: Flask + Postgres + Redis."""

import os

import psycopg
import redis
from flask import Flask, jsonify, redirect, render_template_string, request
from flask.views import MethodView

PAGE = """<!doctype html><title>Todos</title><h1>Todos</h1>
<p>Views: {{ views }}</p>
<form method=post><input name=title required><button>Add</button></form>
<ul>{% for t in todos %}<li>{{ t }}</li>{% endfor %}</ul>"""


def db():
    return psycopg.connect(os.environ["DATABASE_URL"])


class TodosView(MethodView):
    def get(self):
        views = redis.from_url(os.environ["REDIS_URL"]).incr("views")
        with db() as conn:
            rows = conn.execute("SELECT title FROM todos ORDER BY id LIMIT 50").fetchall()
        return render_template_string(PAGE, todos=[r[0] for r in rows], views=views)

    def post(self):
        with db() as conn:
            conn.execute("INSERT INTO todos (title) VALUES (%s)", (request.form["title"],))
        return redirect("/")


def create_app():
    app = Flask(__name__)
    app.add_url_rule("/", view_func=TodosView.as_view("todos"))

    @app.get("/healthz")
    def healthz():
        with db() as conn:
            conn.execute("SELECT 1")
        return jsonify(status="ok")

    return app
