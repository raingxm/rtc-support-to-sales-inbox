"""Declarative base for ticket tables. Schema comes from the connection search_path."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
