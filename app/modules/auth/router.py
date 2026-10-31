from fastapi import APIRouter, Request, status

from app.core.deps import DB, CurrentUser
from app.core.errors import AppError
from app.core.rate_limit import limit_attempts
from app.modules.auth import service
from app.modules.auth.schemas import (
    ChangePasswordIn,
    LoginIn,
    PasswordResetConfirmIn,
    PasswordResetRequestIn,
    RefreshIn,
    RegisterIn,
    SessionOut,
    TokenIn,
    UpdateMeIn,
    UserOut,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(data: RegisterIn, request: Request, db: DB) -> UserOut:
    limit_attempts(request, "register", "any")
    return service.user_out(db, service.register(db, data))


@router.post("/verify-email", response_model=UserOut)
def verify_email(data: TokenIn, db: DB) -> UserOut:
    return service.user_out(db, service.verify_email(db, data.token))


@router.post("/resend-verification", status_code=status.HTTP_204_NO_CONTENT)
def resend_verification(request: Request, user: CurrentUser, db: DB) -> None:
    limit_attempts(request, "resend_verification", user.email)
    if user.email_verified_at is not None:
        raise AppError(409, "already_verified", "Email is already verified")
    service.send_verification_email(db, user)
    db.commit()


@router.post("/login", response_model=SessionOut)
def login(data: LoginIn, request: Request, db: DB) -> SessionOut:
    limit_attempts(request, "login", data.email)
    return service.login(db, data.email, data.password, request.headers.get("User-Agent"))


@router.post("/refresh", response_model=SessionOut)
def refresh(data: RefreshIn, request: Request, db: DB) -> SessionOut:
    return service.refresh(db, data.refresh_token, request.headers.get("User-Agent"))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, user: CurrentUser, db: DB) -> None:
    service.logout(db, request.state.session_id)


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser, db: DB) -> UserOut:
    return service.user_out(db, user)


@router.patch("/me", response_model=UserOut)
def update_me(data: UpdateMeIn, user: CurrentUser, db: DB) -> UserOut:
    for field, value in data.model_dump(exclude_unset=True).items():
        if field in ("full_name", "locale") and value is None:
            continue
        setattr(user, field, value)
    db.commit()
    return service.user_out(db, user)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(data: ChangePasswordIn, request: Request, user: CurrentUser, db: DB) -> None:
    service.change_password(
        db, user, data.current_password, data.new_password, request.state.session_id
    )


@router.post("/password-reset/request", status_code=status.HTTP_204_NO_CONTENT)
def request_password_reset(data: PasswordResetRequestIn, request: Request, db: DB) -> None:
    limit_attempts(request, "password_reset", data.email)
    service.request_password_reset(db, data.email)


@router.post("/password-reset/confirm", status_code=status.HTTP_204_NO_CONTENT)
def confirm_password_reset(data: PasswordResetConfirmIn, db: DB) -> None:
    service.reset_password(db, data.token, data.new_password)
