"""Offline regression for small search categories with no page controls."""
from types import SimpleNamespace
from unittest.mock import patch
import unittest

import vacancy_flow as flow


class Catalog(unittest.TestCase):
    def test_single_page(self):
        for paging in (None, {}, {"next": None}):
            with self.subTest(paging=paging), patch.dict("sys.modules", {"core": SimpleNamespace(norm=lambda v: v)}):
                db = flow.database(":memory:")
                self.addCleanup(db.close)
                flow.put(db, "catalog_BY", dict(page=0, queries=["professional_role=44"], received=0, done=0, partial=0))
                result = dict(criteria={"page":0, "professional_role":["44"]},
                              vacancies=[dict(id=1, name="Analyst")], totalResults=1, paging=paging)
                self.assertEqual(flow.catalog(db, "BY", load=lambda path: {"vacancySearchResult":result}), 1)
                self.assertEqual(flow.get(db, "catalog_BY")["queries"], [])


if __name__ == "__main__":
    unittest.main()
