from fastapi import Depends
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.services.entitlement_service import EntitlementService, KNOWN_FEATURES


def require_entitlement(feature: str):
    """Use as a route dependency whenever a protected feature is implemented."""
    if feature not in KNOWN_FEATURES:
        raise ValueError("Unknown feature.")

    def check(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
        EntitlementService(db).require_feature(user.id, feature)
        return user

    return check
