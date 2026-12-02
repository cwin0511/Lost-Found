from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlmodel import Session, select

from app.db import get_session
from app.models import Location, User
from app.security import current_user, require_admin

router = APIRouter(prefix="/api/locations", tags=["locations"])


class LocationCreate(BaseModel):
    name: str
    parent_id: int | None = None
    level: int = 1


class LocationPatch(BaseModel):
    name: str | None = None
    parent_id: int | None = None
    level: int | None = None


@router.get("")
def list_locations(
    _: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    rows = db.exec(select(Location).order_by(Location.level, Location.id)).all()
    nodes: dict[int, dict[str, Any]] = {}
    roots: list[dict[str, Any]] = []
    for loc in rows:
        nodes[loc.id] = {  # type: ignore[index]
            "id": loc.id,
            "parent_id": loc.parent_id,
            "name": loc.name,
            "level": loc.level,
            "children": [],
        }
    for loc in rows:
        node = nodes[loc.id]  # type: ignore[index]
        if loc.parent_id and loc.parent_id in nodes:
            nodes[loc.parent_id]["children"].append(node)
        else:
            roots.append(node)
    return {"locations": roots}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_location(
    body: LocationCreate,
    _: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    if body.parent_id is not None and db.get(Location, body.parent_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到上層地點")
    loc = Location(name=body.name, parent_id=body.parent_id, level=body.level)
    db.add(loc)
    db.commit()
    db.refresh(loc)
    return loc


@router.patch("/{loc_id}")
def update_location(
    loc_id: int,
    body: LocationPatch,
    _: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    loc = db.get(Location, loc_id)
    if loc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到地點")
    if body.name is not None:
        loc.name = body.name
    if body.parent_id is not None:
        loc.parent_id = body.parent_id
    if body.level is not None:
        loc.level = body.level
    db.add(loc)
    db.commit()
    db.refresh(loc)
    return loc


@router.delete("/{loc_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_location(
    loc_id: int,
    _: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    loc = db.get(Location, loc_id)
    if loc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到地點")
    children = db.exec(select(Location).where(Location.parent_id == loc_id)).first()
    if children is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="請先刪除子地點")
    db.delete(loc)
    db.commit()
