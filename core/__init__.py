from flask import Flask
from .routes import Blueprint
from .integrate import QueryIntegrator
from .scraper import job_scrape
from .scraper import price_scrape ,strategies_vendor,http


def create_app():
    app = Flask(__name__)
    app.integrator=QueryIntegrator()
    from .routes import main
    app.register_blueprint(main)
    return app