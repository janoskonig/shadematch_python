"""Player messages work without an account or a connection to the study DB."""
from unittest.mock import MagicMock

import pytest
from flask import Flask

from app import email_utils, routes


NOTE = {'email': 'player+test@example.org', 'message': 'Játszanék még!'}


@pytest.fixture
def contact(monkeypatch):
    app = Flask(__name__)
    app.testing = True
    app.register_blueprint(routes.main)
    monkeypatch.setattr(routes, '_RATE_LIMIT_BUCKETS', {})
    monkeypatch.setattr(routes, 'RESEARCH_CONTACT_EMAIL', 'owner@example.org')
    monkeypatch.setattr(email_utils, 'resolve_email_settings', lambda: {
        'host': 'smtp.invalid', 'port': 587, 'user': 'test', 'password': 'test',
        'sender': 'app@example.org', 'use_ssl': False, 'use_tls': True,
    })
    smtp = MagicMock()
    monkeypatch.setattr(email_utils.smtplib, 'SMTP', smtp)
    monkeypatch.setattr(email_utils.smtplib, 'SMTP_SSL', smtp)
    return app.test_client(), smtp.return_value.__enter__.return_value.send_message


def test_guest_note_goes_only_to_owner_with_one_reply_address(contact):
    client, send = contact
    message = 'Játszanék még!\n<b>Paint & mix</b>'
    response = client.post('/api/contact', json={
        **NOTE, 'message': message, 'to_email': 'other@example.org',
    })
    assert response.status_code == 200
    assert response.get_json()['status'] == 'success'
    send.assert_called_once()
    mail = send.call_args.args[0]
    assert mail.get_all('To') == ['owner@example.org']
    assert 'Cc' not in mail and 'Bcc' not in mail
    assert mail.get_all('Reply-To') == [NOTE['email']]
    assert mail['From'].addresses[0].addr_spec == 'app@example.org'
    assert message in mail.get_body(('plain',)).get_content()
    assert '&lt;b&gt;Paint &amp; mix&lt;/b&gt;' in mail.get_body(('html',)).get_content()


@pytest.mark.parametrize('invalid', [
    {'email': 'player@example.org\r\nBcc: other@example.org'},
    {'email': 'player@example.org, other@example.org'},
    {'email': 'invalid'},
    {'message': '  '},
    {'message': 'x' * 1001},
    {'website': 'bot'},
])
def test_invalid_contact_never_sends(contact, invalid):
    client, send = contact
    assert client.post('/api/contact', json={**NOTE, **invalid}).status_code == 400
    send.assert_not_called()


def test_contact_rejects_form_posts_and_oversized_bodies(contact):
    client, send = contact
    assert client.post('/api/contact', data=NOTE).status_code == 415
    oversized = {**NOTE, 'extra': 'x' * 16384}
    assert client.post('/api/contact', json=oversized).status_code == 413
    send.assert_not_called()


def test_contact_limit_is_per_address(contact):
    client, send = contact
    for _ in range(3):
        assert client.post('/api/contact', json=NOTE).status_code == 200
    assert client.post('/api/contact', json=NOTE).status_code == 429
    assert send.call_count == 3
    other_ip = {'REMOTE_ADDR': '192.0.2.1'}
    assert client.post('/api/contact', json=NOTE, environ_overrides=other_ip).status_code == 200


def test_failed_delivery_does_not_expose_message_or_address(contact, caplog):
    client, send = contact
    send.side_effect = OSError(f"{NOTE['email']} {NOTE['message']}")
    response = client.post('/api/contact', json=NOTE)
    assert response.status_code == 503
    assert response.get_json() == {'status': 'error'}
    assert NOTE['email'] not in caplog.text
    assert NOTE['message'] not in caplog.text
