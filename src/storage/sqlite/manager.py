"""Composed `SQLiteMetadataManager` combining domain repositories."""

from __future__ import annotations

from storage.sqlite.alerts import SQLiteAlertsMixin
from storage.sqlite.connection import SQLiteConnectionMixin
from storage.sqlite.coverage import SQLiteCoverageMixin
from storage.sqlite.drawings import SQLiteWatchlistDrawingsMixin
from storage.sqlite.fundamentals import SQLiteFundamentalsMixin
from storage.sqlite.governance import SQLiteGovernanceMixin
from storage.sqlite.ml import SQLiteMLMixin
from storage.sqlite.news import SQLiteNewsMixin
from storage.sqlite.news_queries import SQLiteNewsQueriesMixin
from storage.sqlite.paper_research import SQLitePaperResearchMixin
from storage.sqlite.portfolio import SQLitePortfolioMixin
from storage.sqlite.securities import SQLiteSecuritiesMixin
from storage.sqlite.tasks import SQLiteTasksMixin


class SQLiteMetadataManager(
    SQLiteConnectionMixin,
    SQLiteSecuritiesMixin,
    SQLiteCoverageMixin,
    SQLiteTasksMixin,
    SQLiteMLMixin,
    SQLiteNewsMixin,
    SQLiteNewsQueriesMixin,
    SQLitePortfolioMixin,
    SQLiteGovernanceMixin,
    SQLiteAlertsMixin,
    SQLiteFundamentalsMixin,
    SQLiteWatchlistDrawingsMixin,
    SQLitePaperResearchMixin,
):
    """Manages securities, coverage, tasks, ML, news, portfolio, alerts, and fundamentals."""


__all__ = ["SQLiteMetadataManager"]
