"""The daily job still handles push and housekeeping, but never sends email."""
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import db, email_utils, routes  # noqa: E402
from app.i18n import init_i18n  # noqa: E402
from app.models import PushSubscription, User  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    app = Flask(__name__, template_folder=str(ROOT / 'templates'), static_folder=str(ROOT / 'static'))
    app.config.update(TESTING=True, SECRET_KEY='test', SQLALCHEMY_DATABASE_URI='sqlite://',
                      SQLALCHEMY_TRACK_MODIFICATIONS=False)
    db.init_app(app)
    init_i18n(app)
    app.register_blueprint(routes.main)
    monkeypatch.setattr(email_utils, 'send_email', Mock())
    with app.app_context():
        db.create_all()
        db.session.add(User(id='TEST01', birthdate=date(1990, 1, 1), gender='male',
                            email='test@example.org', email_verified_at=datetime.utcnow(),
                            email_opt_in_reminders=True))
        db.session.commit()
        yield app.test_client()


@pytest.mark.parametrize('locale,title,play', [
    ('en', 'ShadeMatch — Match Real Paint Colours', 'Try one round'),
    ('hu', 'ShadeMatch — Keverd ki a valódi festékszíneket', 'Kipróbálok egy kört'),
])
@pytest.mark.parametrize('path', ['/', '/c/missing'])
def test_game_landing_without_shutdown_notice_or_reminder_signup(client, locale, title, play, path):
    page = client.get(path + '?lang=' + locale).get_data(as_text=True)
    assert f'<title>{title}</title>' in page
    assert 'sunset' not in page.lower() and 'shutdown' not in page.lower()
    assert 'Leállítjuk' not in page
    assert f'>{play}</button>' in page
    assert 'id="startBtn"' in page
    assert 'id="contactDialog"' in page and 'data-open-contact' in page
    assert 'id="emailOptIn"' not in page
    assert 'id="recoverIdForm"' in page


def test_daily_cron_skips_verified_subscribers_and_keeps_push_and_housekeeping(client, monkeypatch):
    monkeypatch.setenv('PUSH_CRON_SECRET', 'test-cron')
    monkeypatch.setenv('VAPID_PRIVATE_KEY', 'private')
    monkeypatch.setenv('VAPID_PUBLIC_KEY', 'public')
    push = Mock()
    monkeypatch.setitem(sys.modules, 'pywebpush', SimpleNamespace(webpush=push, WebPushException=Exception))
    sweep = Mock(return_value=2)
    monkeypatch.setattr(routes.match_service, 'abandon_stale_matches', sweep)
    db.session.add(PushSubscription(user_id='TEST01', endpoint='https://example.org/push',
                                    p256dh='test', auth='test'))
    db.session.commit()

    response = client.post('/push/send-daily', headers={'X-Cron-Secret': 'test-cron'})
    assert response.status_code == 200
    result = response.get_json()
    assert result['email_sent'] == result['email_failed'] == result['email_skipped_unverified'] == 0
    email_utils.send_email.assert_not_called()
    assert result['sent'] == 1 and result['matches_abandoned'] == 2
    push.assert_called_once()
    sweep.assert_called_once()
    assert db.session.get(User, 'TEST01').email_opt_in_reminders is True


@pytest.mark.parametrize('locale', ['en', 'hu'])
def test_old_registration_form_cannot_opt_in_and_verification_still_works(client, locale):
    response = client.post('/register?lang=' + locale, json={
        'email': 'new@example.org', 'gender': 'female', 'birthdate': '1990-01-01',
        'consent_version': routes.RESEARCH_CONSENT_VERSION, 'email_opt_in_reminders': True,
    })
    assert response.status_code == 200
    user = db.session.get(User, response.get_json()['userId'])
    assert user.email_opt_in_reminders is False
    messages = [call.kwargs for call in email_utils.send_email.call_args_list
                if call.kwargs.get('to_email') == user.email]
    assert len(messages) == 1
    for body in (messages[0]['text'], messages[0]['html']):
        assert '/email/verify?token=' in body
        assert ('Erősítsd meg az e-mail-címedet' if locale == 'hu' else 'Confirm your email') in body
        assert 'reminder' not in body.lower() and 'emlékeztető' not in body.lower()


def test_old_unsubscribe_link_works_and_settings_cannot_resubscribe(client):
    token = email_utils.make_unsubscribe_token('TEST01')
    response = client.post('/email/unsubscribe', query_string={'token': token})
    assert response.status_code == 200
    assert db.session.get(User, 'TEST01').email_opt_in_reminders is False
    response = client.post('/api/user/email-settings', json={
        'user_id': 'TEST01', 'email_opt_in_reminders': True,
    })
    assert response.get_json()['email_opt_in_reminders'] is False
