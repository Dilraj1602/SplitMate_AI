from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.app.schemas.auth import LoginRequest, RegisterRequest
from backend.app.schemas.product import AutopayCreate, ExpenseCreate, ProfilePatch


def _expense(total_amount: str, description: str = "Dinner"):
    return {
        "description": description,
        "expense_date": date.today(),
        "currency": "INR",
        "total_amount": total_amount,
        "paid_by_user_id": uuid4(),
        "split_type": "equal",
        "splits": [{"user_id": uuid4(), "amount": "0.00"}],
    }


@pytest.mark.parametrize("amount", ["-1.00", "0", "1.234", "10000000000.00"])
def test_expense_amount_rejects_negative_zero_precision_and_numeric_overflow(amount):
    with pytest.raises(ValidationError):
        ExpenseCreate.model_validate(_expense(amount))


def test_expense_amount_accepts_supported_maximum_and_trims_description():
    payload = ExpenseCreate.model_validate(_expense("9999999999.99", "  Dinner  "))
    assert payload.total_amount == Decimal("9999999999.99")
    assert payload.description == "Dinner"


def test_registration_rejects_whitespace_only_display_name():
    with pytest.raises(ValidationError):
        RegisterRequest.model_validate({
            "display_name": "   ",
            "username": "valid_user",
            "email": "valid@example.com",
            "password": "123456",
        })


def test_login_password_requires_six_characters():
    with pytest.raises(ValidationError):
        LoginRequest.model_validate({"email": "valid@example.com", "password": "12345"})


def test_legacy_calcutta_timezone_alias_normalizes_for_autopay_and_profile():
    user_id = uuid4()
    payload = AutopayCreate.model_validate({
        "description": "Test", "amount": "100", "payer_user_id": user_id,
        "split_type": "equal", "splits": [{"user_id": user_id, "amount": "100"}],
        "frequency": "monthly", "start_date": "2026-12-13", "timezone": "Asia/Calcutta",
    })
    assert payload.timezone == "Asia/Kolkata"
    assert ProfilePatch(timezone="Asia/Calcutta").timezone == "Asia/Kolkata"


def test_invalid_timezone_is_rejected():
    with pytest.raises(ValidationError, match="valid IANA timezone"):
        ProfilePatch(timezone="Not/A_Timezone")
