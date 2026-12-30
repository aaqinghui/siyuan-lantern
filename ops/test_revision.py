"""Regression tests for inconsistent store visibility and the five-asset release."""

import copy
import unittest
from unittest.mock import patch
from contract import Refuse, sha, release_record
from market import publish
from test_release import (
    V,
    PREVIOUS,
    SHA,
    RAW,
    Hub,
    SyntheticMarket,
    fixture,
    Machine,
    supporting,
)
from controller import reconcile


class Visibility(SyntheticMarket):
    def __init__(self, catalog, updates):
        super().__init__()
        self.catalog = catalog
        self.answer = updates
        self.reads = 0

    def rows(self, which, previous=None):
        return self.answer if which == "updates" else self.catalog

    def request(self, path, limit):
        self.reads += 1
        return RAW


class ReconciliationTests(unittest.TestCase):
    def test_updates_without_catalog_never_posts(self):
        meta = Hub().fetch(101)[0]
        active = (V, sha(RAW), "/download")
        newer = ("99.0.0", sha(RAW), "/download")
        other = (V, "9" * 64, "/download")
        stale = (PREVIOUS, "8" * 64, "/download")
        for rows, updates in [
            ([], [active]),
            ([], [newer]),
            ([], [other]),
            ([], [active, active]),
            ([stale], [active]),
            ([stale], [newer]),
            ([active], [other]),
            ([active], []),
            ([stale, stale], [stale]),
            ([active, active], [active]),
        ]:
            with self.subTest(rows=len(rows), updates=len(updates)):
                store = Visibility(rows, updates)
                with self.assertRaises(Refuse):
                    publish(store, meta, RAW, "publish")
                self.assertEqual(store.calls, 0)

    def test_lag_rechecks_without_upload(self):
        row = (V, sha(RAW), "/download")
        store = Visibility([], [row])
        with patch.object(store, "rows", side_effect=[[], [row], [row], [row]]):
            self.assertEqual(
                publish(store, Hub().fetch(101)[0], RAW, "publish"), "verified"
            )
        self.assertEqual(store.calls, 0)
        self.assertEqual(store.reads, 1)

    def test_all_release_assets_bound(self):
        release, data = fixture()
        manifest = release_record(release, SHA, data, RAW, supporting(data))
        self.assertEqual(len(release["assets"]), 5)
        for pos in range(5):
            changed = copy.deepcopy(release)
            changed["assets"][pos]["id"] += 100
            self.assertNotEqual(
                release_record(changed, SHA, data, RAW, supporting(data))[1],
                manifest[1],
            )
            swapped = copy.deepcopy(release)
            swapped["assets"][pos]["digest"] = "sha256:" + "0" * 64
            with self.assertRaises(Refuse):
                release_record(swapped, SHA, data, RAW, supporting(data))
            missing = copy.deepcopy(release)
            del missing["assets"][pos]
            with self.assertRaises(Refuse):
                release_record(missing, SHA, data, RAW, supporting(data))

    def test_initial_adoption_must_validate_resources_before_market(self):
        machine = Machine()
        machine.broken.add("preflight")
        with self.assertRaises(Refuse):
            reconcile(Hub(), machine, {"phase": "adopt"}, lambda s: None, 101, True)
        self.assertNotIn("store-publish", machine.calls)
