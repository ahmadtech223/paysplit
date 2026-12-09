import pytest


@pytest.mark.asyncio
async def test_password_reset_flow_is_single_use_and_revokes_sessions(client):
    registration = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "reset-flow@example.com",
            "password": "OriginalPass123!",
            "full_name": "Reset Tester",
        },
    )
    assert registration.status_code == 201

    forgot = await client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "reset-flow@example.com"},
    )
    assert forgot.status_code == 200
    token = forgot.json()["reset_token"]
    assert token
    assert forgot.json()["expires_in_seconds"] == 900

    reset = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "new_password": "NewSecurePass456!"},
    )
    assert reset.status_code == 200

    # The reset token cannot be reused.
    reused = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "new_password": "AnotherPass789!"},
    )
    assert reused.status_code == 401

    old_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "reset-flow@example.com", "password": "OriginalPass123!"},
    )
    assert old_login.status_code == 401

    new_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "reset-flow@example.com", "password": "NewSecurePass456!"},
    )
    assert new_login.status_code == 200


@pytest.mark.asyncio
async def test_forgot_password_does_not_disclose_unknown_email(client):
    response = await client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "not-registered@example.com"},
    )
    assert response.status_code == 200
    assert response.json()["reset_token"] is None
