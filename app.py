"""DeeptechIndia.org Flask application factory.

Development:  flask --app app run --debug
Production:   gunicorn -c gunicorn.conf.py "app:create_app()"
"""
import logging
import os
from datetime import date

from dotenv import load_dotenv

load_dotenv()  # must run before config reads the environment

from flask import Flask, abort, render_template, request, url_for  # noqa: E402
from flask_login import current_user  # noqa: E402
from flask_wtf.csrf import CSRFError  # noqa: E402
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402
from werkzeug.routing import IntegerConverter  # noqa: E402

from config import CONFIGS  # noqa: E402
from extensions import csrf, db, limiter, login_manager, migrate  # noqa: E402
from utils.formatting import register_filters  # noqa: E402
from utils.security import apply_security_headers, json_error, wants_json  # noqa: E402


def create_app(config_name=None, overrides=None):
    config_name = config_name or os.environ.get("APP_ENV", "development")
    config_class = CONFIGS[config_name]
    if config_name == "production":
        problems = config_class.validate()
        if problems:
            raise RuntimeError("Unsafe production configuration:\n- " + "\n- ".join(problems))

    app = Flask(__name__, instance_relative_config=True)
    # <int:...> URL parts above the database's integer range made PostgreSQL
    # fail the lookup with a 500; now they're simply a 404.
    app.url_map.converters["int"] = _DbIntConverter
    app.config.from_object(config_class)
    app.config.update(overrides or {})
    app.config["ENV_NAME"] = config_name
    os.makedirs(app.instance_path, exist_ok=True)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    if config_name == "production":
        # Trust one reverse proxy (nginx / load balancer) for scheme and client IP.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    _configure_logging(app)
    _init_monitoring(app)

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True)
    csrf.init_app(app)
    limiter.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "info"
    login_manager.session_protection = "basic"

    import models  # noqa: F401  (registers every table)
    from models import User

    @login_manager.user_loader
    def load_user(user_id):
        # The id carries a key derived from the password hash, so changing or
        # resetting the password signs out every other session and device.
        return User.from_session_id(user_id)

    @login_manager.unauthorized_handler
    def unauthorized():
        from flask import flash, redirect, url_for
        if wants_json():
            return json_error("Sign in required.", 401)
        flash(login_manager.login_message, "info")
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))

    _register_blueprints(app)
    register_filters(app)
    _register_context(app)
    _register_error_handlers(app)

    @app.before_request
    def reject_nul_bytes():
        # PostgreSQL text can't hold NUL (U+0000): such input crashed the query
        # with a 500. No legitimate input contains it, so refuse it up front.
        # The webhook reads its raw, signature-checked body itself; uploaded
        # file contents are not form values and aren't checked here.
        if request.endpoint == "payments.webhook":
            return None
        if _has_nul(request.path) or _has_nul(request.args.to_dict(flat=False)):
            abort(400, "The request contains an invalid character.")
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.is_json:
                values = request.get_json(silent=True)
            else:
                values = request.form.to_dict(flat=False)
            if _has_nul(values):
                abort(400, "The request contains an invalid character.")
        return None

    @app.after_request
    def security_headers(response):
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return apply_security_headers(response, https=config_name == "production")

    from commands import register_commands
    register_commands(app)
    return app


class _DbIntConverter(IntegerConverter):
    def __init__(self, map, *args, **kwargs):
        kwargs.setdefault("max", 2**31 - 1)
        super().__init__(map, *args, **kwargs)


def _has_nul(value):
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_nul(v) for v in value)
    return False


def _register_blueprints(app):
    from routes.admin import bp as admin_bp
    from routes.auth import bp as auth_bp
    from routes.bidding import bp as bidding_bp
    from routes.categories import bp as categories_bp
    from routes.dashboard import api as notifications_bp
    from routes.dashboard import bp as dashboard_bp
    from routes.funding import bp as funding_bp
    from routes.investors import bp as investors_bp
    from routes.pages import bp as pages_bp
    from routes.payments import bp as payments_bp
    from routes.startup_map import bp as startup_map_bp
    from routes.startups import bp as startups_bp
    from routes.team import bp as team_bp

    for blueprint in (startups_bp, auth_bp, categories_bp, funding_bp, investors_bp, startup_map_bp,
                      dashboard_bp, notifications_bp, team_bp, bidding_bp, payments_bp, admin_bp, pages_bp):
        app.register_blueprint(blueprint)


# Where the Back link goes when there is no previous page, such as a shared link.
# Pages not listed go to the homepage. None means the page has no Back link.
BACK_PARENTS = {
    "startups.index": None,
    "auth.forgot_password": None,  # has its own "Back to sign in" link
    "payments.mock_checkout": None,  # has its own "Cancel and return" button
    "auth.reset_password": "auth.login",
    "bidding.manage": "dashboard.overview",
    "bidding.history": "bidding.manage",
    "bidding.review": "bidding.manage",
    "bidding.result": "bidding.manage",
    "dashboard.company_profile": "dashboard.overview",
    "dashboard.payments": "dashboard.overview",
    "team.team_page": "dashboard.overview",
}


def _register_context(app):
    from sqlalchemy import func, select

    from models import Category, Notification

    @app.url_defaults
    def version_static_urls(endpoint, values):
        # A new file means a new URL, so long browser caching never serves stale CSS or JS.
        if endpoint == "static" and "filename" in values and "v" not in values:
            try:
                values["v"] = int(os.path.getmtime(os.path.join(app.static_folder, values["filename"])))
            except OSError:
                pass

    def back_url():
        endpoint = request.endpoint
        if endpoint == "dashboard.settings" and current_user.is_authenticated:
            from routes.auth import home_for
            return home_for(current_user)
        parent = BACK_PARENTS.get(endpoint, "startups.index")
        return url_for(parent) if parent else None

    def absolute_url(path):
        return path if path.startswith(("http://", "https://")) else app.config["SITE_URL"].rstrip("/") + path

    @app.context_processor
    def inject_globals():
        unread = 0
        if current_user.is_authenticated:
            unread = db.session.scalar(
                select(func.count(Notification.id)).where(Notification.user_id == current_user.id,
                                                          Notification.read_at.is_(None))
            ) or 0
        nav_categories = db.session.scalars(select(Category).order_by(Category.sort_order, Category.name)).all()
        return {
            "site_name": app.config["SITE_NAME"],
            "nav_categories": nav_categories,
            "unread_notifications": unread,
            "payment_provider": app.config["PAYMENT_PROVIDER"],
            "current_year": date.today().year,
            "support_email": app.config["SUPPORT_EMAIL"],
            "legal_entity": app.config["LEGAL_ENTITY_NAME"],
            "absolute_url": absolute_url,
            "back_url": back_url,
        }


def _register_error_handlers(app):
    def render_error(status, title, message):
        if wants_json():
            return json_error(message, status)
        return render_template("error.html", status=status, title=title, message=message), status

    @app.errorhandler(400)
    def bad_request(e):
        return render_error(400, "Bad request", getattr(e, "description", "The request could not be understood."))

    @app.errorhandler(CSRFError)
    def csrf_error(e):
        return render_error(400, "Session expired", "Your form expired. Reload the page and try again.")

    @app.errorhandler(403)
    def forbidden(e):
        return render_error(403, "Access denied", "You don't have permission to view this page.")

    @app.errorhandler(404)
    def not_found(e):
        return render_error(404, "Page not found", "We couldn't find what you were looking for.")

    @app.errorhandler(405)
    def method_not_allowed(e):
        return render_error(405, "Not allowed", "That action isn't supported here.")

    @app.errorhandler(413)
    def too_large(e):
        return render_error(413, "Upload too large", "Files must be smaller than 8 MB in total.")

    @app.errorhandler(429)
    def rate_limited(e):
        return render_error(429, "Slow down", "Too many attempts. Please wait a minute and try again.")

    @app.errorhandler(500)
    def server_error(e):
        db.session.rollback()
        return render_error(500, "Something went wrong", "Our team has been notified. Please try again shortly.")


def _configure_logging(app):
    level = logging.DEBUG if app.debug else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _init_monitoring(app):
    dsn = app.config.get("SENTRY_DSN")
    if not dsn:
        if app.config["ENV_NAME"] == "production":
            app.logger.warning("SENTRY_DSN is not set: errors on the live site will only reach the logs")
        return
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
    except ImportError:
        app.logger.warning("SENTRY_DSN is set but sentry-sdk is not installed")
        return
    sentry_sdk.init(dsn=dsn, integrations=[FlaskIntegration()], traces_sample_rate=0.1, send_default_pii=False)
