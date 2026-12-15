#!/usr/bin/env python3
"""Aggregation tests for the sales readout. No App Store Connect calls."""

from __future__ import annotations

import gzip
import unittest
from datetime import date

import asc_readout as readout


APP = "6803257519"
BUNDLE = "app.access.keyboard.6M3Z27M69P"
LIFETIME = f"{BUNDLE}.pro.lifetime"
MONTHLY = f"{BUNDLE}.pro.monthly"
SECRET_A = "DO-NOT-PRINT-CODE-A"
SECRET_B = "DO-NOT-PRINT-CODE-B"


def sales_row(**overrides: str) -> dict[str, str]:
    row = {
        "sku": BUNDLE,
        "title": "access: keyboard",
        "product type identifier": "1F",
        "units": "1",
        "developer proceeds": "0.00",
        "begin date": "11/20/2026",
        "end date": "11/20/2026",
        "customer currency": "GBP",
        "currency of proceeds": "GBP",
        "apple identifier": APP,
        "customer price": "0.00",
        "promo code": "",
        "parent identifier": "",
    }
    row.update(overrides)
    return row


class SalesAggregationTests(unittest.TestCase):
    def test_lifetime_promo_units_keep_price_and_drop_codes(self) -> None:
        bucket = readout.SalesBucket()
        names = readout.NameGuard()
        readout.add_sales_row(
            bucket,
            sales_row(
                sku=LIFETIME,
                title="Pro Lifetime",
                **{
                    "product type identifier": "IA1",
                    "units": "1",
                    "developer proceeds": "0.00",
                    "customer price": "0.00",
                    "promo code": SECRET_A,
                    "apple identifier": "111",
                    "parent identifier": APP,
                    "end date": "11/22/2026",
                },
            ),
            APP,
            BUNDLE,
            names,
        )
        readout.add_sales_row(
            bucket,
            sales_row(
                sku=LIFETIME,
                title="Pro Lifetime",
                **{
                    "product type identifier": "IA1",
                    "units": "1",
                    "developer proceeds": "0.00",
                    "customer price": "0.00",
                    "promo code": SECRET_B,
                    "apple identifier": "111",
                    "parent identifier": APP,
                    "end date": "11/23/2026",
                },
            ),
            APP,
            BUNDLE,
            names,
        )
        readout.add_sales_row(
            bucket,
            sales_row(
                sku=MONTHLY,
                title="Pro Monthly",
                **{
                    "product type identifier": "IAY",
                    "units": "1",
                    "developer proceeds": "2.79",
                    "customer price": "3.99",
                    "promo code": "",
                    "apple identifier": "222",
                    "parent identifier": APP,
                },
            ),
            APP,
            BUNDLE,
            names,
        )
        readout.add_sales_row(
            bucket,
            sales_row(**{"product type identifier": "1F", "units": "19"}),
            APP,
            BUNDLE,
            names,
        )
        readout.add_sales_row(
            bucket,
            sales_row(**{"product type identifier": "3", "units": "4", "title": "access: keyboard"}),
            APP,
            BUNDLE,
            names,
        )
        readout.add_sales_row(
            bucket,
            sales_row(**{"product type identifier": "7F", "units": "6"}),
            APP,
            BUNDLE,
            names,
        )
        readout.add_sales_row(
            bucket,
            sales_row(
                sku="other.app",
                title="Other",
                **{"apple identifier": "999", "units": "50", "promo code": "OTHER-SECRET"},
            ),
            APP,
            BUNDLE,
            names,
        )
        text = "\n".join(readout.render_sales("SALES SUMMARY DAILY lifetime", "SALES/SUMMARY/DAILY/1_0", bucket, []))
        self.assertNotIn(SECRET_A, text)
        self.assertNotIn(SECRET_B, text)
        self.assertNotIn("OTHER-SECRET", text)
        self.assertIn("app_units=19 by_product_type=1F:19", text)
        self.assertIn("redownloads=4 by_product_type=3:4", text)
        self.assertIn("updates=6 by_product_type=7F:6", text)
        self.assertIn("first_time_downloads=not_separated_in_SALES_SUMMARY", text)
        self.assertIn(
            f"iap sku={LIFETIME} title=Pro Lifetime product_type=IA1 units=2 "
            "promo_code_column_units=2 zero_price_units=2 paid_units=0 redemption_like_units=2",
            text,
        )
        self.assertIn(
            f"iap_price sku={LIFETIME} title=Pro Lifetime product_type=IA1 units=2 "
            "classification=promo_code_column customer_price_per_unit=0 customer_currency=GBP "
            "developer_proceeds_per_unit=0 proceeds_currency=GBP "
            "extended_customer_price=0 extended_developer_proceeds=0",
            text,
        )
        self.assertIn(
            f"iap sku={MONTHLY} title=Pro Monthly product_type=IAY units=1 "
            "promo_code_column_units=0 zero_price_units=0 paid_units=1 redemption_like_units=0",
            text,
        )
        self.assertIn(
            "classification=paid customer_price_per_unit=3.99 customer_currency=GBP "
            "developer_proceeds_per_unit=2.79 proceeds_currency=GBP "
            "extended_customer_price=3.99 extended_developer_proceeds=2.79",
            text,
        )
        self.assertNotIn("units=50", text)

    def test_zero_price_without_promo_column_is_not_paid(self) -> None:
        bucket = readout.SalesBucket()
        names = readout.NameGuard()
        readout.add_sales_row(
            bucket,
            sales_row(
                sku=LIFETIME,
                title="Pro Lifetime",
                **{
                    "product type identifier": "IA1",
                    "units": "2",
                    "customer price": "0",
                    "developer proceeds": "0",
                    "promo code": "",
                    "parent identifier": APP,
                    "apple identifier": "111",
                },
            ),
            APP,
            BUNDLE,
            names,
        )
        text = "\n".join(readout.render_sales("lifetime", "SALES/SUMMARY/DAILY/1_0", bucket, []))
        self.assertIn("classification=zero_price", text)
        self.assertIn("promo_code_column_units=0", text)
        self.assertIn("zero_price_units=2", text)
        self.assertIn("paid_units=0", text)

    def test_last_seven_days_are_the_newest_available(self) -> None:
        days = readout.report_dates(date(2026, 11, 6), date(2026, 11, 27))
        self.assertEqual(len(days), 22)
        self.assertEqual(days[0], date(2026, 11, 27))
        self.assertEqual(days[-1], date(2026, 11, 6))
        last = readout.newest_dates(days, 7)
        self.assertEqual(last[0], date(2026, 11, 27))
        self.assertEqual(last[-1], date(2026, 11, 21))

    def test_subscription_invalid_vendor_is_recognized(self) -> None:
        body = (
            '{"errors":[{"status":"400","code":"PARAMETER_ERROR.INVALID",'
            '"title":"A parameter has an invalid value",'
            '"detail":"Invalid vendor number specified. Try again."}]}'
        )
        self.assertTrue(readout.is_vendor_error(400, body))
        self.assertFalse(readout.is_skippable_report_day(400, body))

    def test_invalid_future_date_does_not_stop_the_range(self) -> None:
        body = (
            '{"errors":[{"status":"400","code":"PARAMETER_ERROR.INVALID",'
            '"detail":"Invalid date."}]}'
        )
        self.assertTrue(readout.is_skippable_report_day(400, body))
        self.assertTrue(readout.is_unavailable(404, '{"errors":[{"detail":"There were no sales for the date specified."}]}'))


class SubscriptionAggregationTests(unittest.TestCase):
    def test_trials_and_offer_codes_are_counts_only(self) -> None:
        names = readout.NameGuard()
        events = readout.EventTotals()
        readout.add_event_row(
            events,
            {
                "app apple id": APP,
                "subscription name": "Pro Monthly",
                "event": "Start Introductory Offer",
                "subscription offer type": "Free Trial",
                "subscription offer name": SECRET_A,
                "quantity": "3",
                "event date": "2026-11-20",
            },
            APP,
            names,
        )
        readout.add_event_row(
            events,
            {
                "app apple id": APP,
                "subscription name": "Pro Yearly",
                "event": "Start Introductory Offer",
                "subscription offer type": "Pay Up Front",
                "subscription offer name": SECRET_B,
                "quantity": "1",
                "event date": "2026-11-21",
            },
            APP,
            names,
        )
        event_text = "\n".join(readout.render_events("SUBSCRIPTION_EVENT/SUMMARY/DAILY/1_3", events))
        self.assertIn("trials_started=3 subscription=Pro Monthly event=Start Introductory Offer offer_type=Free Trial", event_text)
        self.assertNotIn("trials_started=1 subscription=Pro Yearly", event_text)
        self.assertNotIn(SECRET_A, event_text)
        self.assertNotIn(SECRET_B, event_text)

        redemptions = readout.RedemptionTotals()
        readout.add_redemption_row(
            redemptions,
            {
                "app apple id": APP,
                "subscription name": "Pro Yearly",
                "offer reference name": SECRET_A,
                "offer code": SECRET_B,
                "redemptions": "2",
                "date": "2026-11-22",
            },
            APP,
            names,
        )
        redemption_text = "\n".join(
            readout.render_redemptions("SUBSCRIPTION_OFFER_CODE_REDEMPTION/SUMMARY/DAILY/1_0", redemptions)
        )
        self.assertIn("redemption_count=2", redemption_text)
        self.assertIn("subscription=Pro Yearly", redemption_text)
        self.assertNotIn(SECRET_A, redemption_text)
        self.assertNotIn(SECRET_B, redemption_text)

    def test_subscriber_ids_are_counted_not_printed(self) -> None:
        names = readout.NameGuard()
        totals = readout.aggregate_subscribers(
            [
                {
                    "app apple id": APP,
                    "subscription name": "Pro Monthly",
                    "subscription offer type": "Free Trial",
                    "subscriber id": "subscriber-secret-1",
                    "event date": "2026-11-26",
                },
                {
                    "app apple id": APP,
                    "subscription name": "Pro Monthly",
                    "subscription offer type": "Free Trial",
                    "subscriber id": "subscriber-secret-1",
                    "event date": "2026-11-26",
                },
                {
                    "app apple id": APP,
                    "subscription name": "Pro Monthly",
                    "subscription offer type": "",
                    "subscriber id": "subscriber-secret-2",
                    "event date": "2026-11-25",
                },
            ],
            APP,
            names,
        )
        text = "\n".join(readout.render_subscribers("SUBSCRIBER/DETAILED/DAILY/1_3", totals))
        self.assertIn("subscribers=1 subscription=Pro Monthly offer_type=Free Trial", text)
        self.assertNotIn("subscriber-secret", text)
        self.assertEqual(totals.date, date(2026, 11, 26))


class AnalyticsSelectionTests(unittest.TestCase):
    def test_standard_commerce_reports_are_kept(self) -> None:
        reports = [
            {"name": "App Downloads Detailed", "attributes": {"name": "App Downloads Detailed", "category": "COMMERCE"}},
            {"name": "App Downloads Standard", "attributes": {"name": "App Downloads Standard", "category": "COMMERCE"}},
            {"name": "App Store Purchases", "attributes": {"name": "App Store Purchases", "category": "COMMERCE"}},
            {"name": "App Store Subscription Event Report", "attributes": {"name": "App Store Subscription Event Report", "category": "COMMERCE"}},
            {"name": "Metal Command Queues", "attributes": {"name": "Metal Command Queues", "category": "FRAMEWORK_USAGE"}},
        ]
        chosen = [readout.report_name(report) for report in readout.prefer_standard(reports)]
        self.assertIn("App Downloads Standard", chosen)
        self.assertNotIn("App Downloads Detailed", chosen)
        self.assertIn("App Store Purchases", chosen)
        self.assertIn("App Store Subscription Event Report", chosen)
        self.assertNotIn("Metal Command Queues", chosen)

    def test_gzip_tsv_round_trip_and_vendor_filename(self) -> None:
        raw = "SKU\tUnits\napp\t2\n".encode()
        text = readout.decode_report_body(gzip.compress(raw))
        rows = list(readout.iter_tsv(text))
        self.assertEqual(rows, [{"sku": "app", "units": "2"}])
        self.assertEqual(
            readout.vendors_in_filename('attachment; filename="S_D_87654321_20261127.txt.gz"'),
            ["87654321"],
        )
        self.assertEqual(
            readout.vendor_candidates_from_text(
                "Invalid vendor number specified. Try again. Valid vendor numbers are: 87654321.",
                {"00000000"},
            ),
            ["87654321"],
        )


if __name__ == "__main__":
    unittest.main()
