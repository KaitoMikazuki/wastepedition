from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, jsonify
from flask_sqlalchemy import SQLAlchemy

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///wastepedition.db"
db = SQLAlchemy(app)

@app.cli.command("init-db")
def init_db():
    db.drop_all()
    db.create_all()
    db.session.add(User(name="Kaito", email="kaito@example.com"))
    db.session.add_all([
        Junkshop(name="Sample Junkshop A", address="Katipunan Ave", lat=14.6390, lng=121.0750,
                 hours="8AM-5PM", rate_per_kg=15),
        Junkshop(name="Sample Junkshop B", address="Esteban Abada St", lat=14.6365, lng=121.0710,
                 hours="7AM-6PM", rate_per_kg=14),
    ])
    db.session.commit()
    print("Database ready.")


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    transactions = db.relationship("Transaction", backref="user")


class Junkshop(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    address = db.Column(db.String(200))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    hours = db.Column(db.String(50))
    rate_per_kg = db.Column(db.Float, default=0)
    transactions = db.relationship("Transaction", backref="junkshop")


class Transaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    junkshop_id = db.Column(db.Integer, db.ForeignKey("junkshop.id"), nullable=False)
    weight_kg = db.Column(db.Float, nullable=False)
    amount = db.Column(db.Float)
    status = db.Column(db.String(20), default="pending")  # pending -> verified by junkshop
    created_at = db.Column(db.DateTime, default=datetime.now)