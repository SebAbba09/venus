"""Short times of the side list of conversations (15/12/2026)."""
from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import SimpleTestCase, override_settings

from .templatetags.chat_fr import depuis_court


@override_settings(TIME_ZONE='UTC', USE_TZ=True)
class DepuisCourtTests(SimpleTestCase):
    maintenant = datetime(2026, 12, 15, 18, 0, tzinfo=dt_timezone.utc)

    def _depuis(self, **ecart):
        return depuis_court(self.maintenant - timedelta(**ecart), self.maintenant)

    def test_short_times(self):
        self.assertEqual(self._depuis(seconds=20), 'à l’instant')
        self.assertEqual(self._depuis(minutes=5), '5 min')
        self.assertEqual(self._depuis(hours=2), '2 h')
        self.assertEqual(self._depuis(hours=26), 'Hier')
        self.assertEqual(self._depuis(days=3), '3 j')
        self.assertEqual(self._depuis(days=10), '5 déc.')

    def test_yesterday_evening_is_hier_even_under_24_hours(self):
        self.assertEqual(self._depuis(hours=19), 'Hier')

    def test_empty_value(self):
        self.assertEqual(depuis_court(None), '')
