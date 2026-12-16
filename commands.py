"""Flask CLI commands: seeding, setup, admin creation and scheduled maintenance.

    flask --app app seed               # SAMPLE data for development
    flask --app app setup              # base data every environment needs (safe to re-run)
    flask --app app create-admin       # interactive
    flask --app app bids maintain      # run from cron every 5 minutes
    flask --app app payments reconcile # run from cron every 10 minutes
    flask --app app images small       # small copies of photos for cards (safe to re-run)
"""
import getpass
from datetime import timedelta

import click
from flask import current_app
from flask.cli import AppGroup
from sqlalchemy import select

from extensions import db
from models import Payment, User, utcnow
from models.payment import PAY_CREATED
from models.user import ROLE_ADMIN

bids_cli = AppGroup("bids", help="Bidding maintenance.")
payments_cli = AppGroup("payments", help="Payment maintenance.")
images_cli = AppGroup("images", help="Image maintenance.")


@images_cli.command("small")
def images_small():
    """Create the small copies cards use, for bundled photos and existing uploads.

    New uploads get theirs automatically; this covers images added before that
    and the category photos in static/images/photos. Existing copies are kept.
    """
    import os
    from utils.uploads import make_small_copy, small_path
    roots = [os.path.join(current_app.static_folder, "images", "photos"), current_app.config["UPLOAD_FOLDER"]]
    made = 0
    for root in roots:
        for folder, _, files in os.walk(root):
            for name in files:
                path = os.path.join(folder, name)
                if not name.lower().endswith((".jpg", ".jpeg", ".png")) or ".sm." in name:
                    continue
                if os.path.exists(small_path(path)):
                    continue
                try:
                    made += make_small_copy(path)
                except OSError as exc:
                    click.echo(f"Skipped {path}: {exc}")
    click.echo(f"Created {made} small copies.")


@bids_cli.command("maintain")
def bids_maintain():
    """Expire abandoned checkouts, then rebuild positions."""
    from services import bidding_service, ranking_service
    rules = ranking_service.get_rules(lock=True)
    expired = bidding_service.expire_stale_checkouts()
    changes = ranking_service.recompute_rankings(rules)
    db.session.commit()
    click.echo(f"Expired {len(expired)} checkouts; {len(changes)} ranking changes.")


@payments_cli.command("reconcile")
@click.option("--older-than", default=5, help="Minutes since the order was created.")
def payments_reconcile(older_than):
    """Ask the provider about orders whose webhook never arrived."""
    from services import payment_service
    cutoff = utcnow() - timedelta(minutes=older_than)
    pending = db.session.scalars(
        select(Payment).where(Payment.status == PAY_CREATED, Payment.created_at <= cutoff)
    ).all()
    for payment in pending:
        # One order the provider can't answer for must not hold up the rest.
        try:
            status = payment_service.reconcile(payment)
        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception("Reconcile failed for %s", payment.receipt)
            click.echo(f"{payment.receipt}: error ({exc})")
            continue
        click.echo(f"{payment.receipt}: {status}")
    click.echo(f"Checked {len(pending)} payments.")


def register_commands(app):
    app.cli.add_command(bids_cli)
    app.cli.add_command(payments_cli)
    app.cli.add_command(images_cli)

    @app.cli.command("seed")
    @click.option("--reset", is_flag=True, help="Drop and recreate all tables first (DESTROYS DATA).")
    def seed(reset):
        """Load clearly-labelled SAMPLE data for local development."""
        if current_app.config["ENV_NAME"] == "production":
            raise click.ClickException("Refusing to seed sample data in production.")
        from seed import seed_database
        if reset:
            db.drop_all()
        db.create_all()
        summary = seed_database()
        click.echo(summary)

    @app.cli.command("setup")
    def setup():
        """Create the categories and bidding rules. Keeps existing rows, so it is safe to re-run."""
        from seed import ensure_base_data
        created = ensure_base_data()
        db.session.commit()
        click.echo(f"Base data ready: {created} new categories.")

    @app.cli.command("create-admin")
    @click.option("--email", prompt=True)
    @click.option("--name", prompt=True, default="Platform Admin")
    def create_admin(email, name):
        """Create (or promote) an administrator account."""
        password = getpass.getpass("Password (min 10 chars): ")
        if len(password) < 10:
            raise click.ClickException("Password too short.")
        user = db.session.scalars(select(User).where(User.email == email.lower())).first()
        if user is None:
            user = User(email=email.lower(), name=name)
            db.session.add(user)
        user.role = ROLE_ADMIN
        user.email_verified_at = user.email_verified_at or utcnow()
        user.set_password(password)
        db.session.commit()
        click.echo(f"Admin ready: {user.email}")
