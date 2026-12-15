from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

PROXY = "172.31.241.1"


@override_settings(TRUSTED_PROXIES=["172.31.241.0/24"])
class AdminLoginLimitTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_superuser("organizer", "organizer@example.org", "secret")

    def log_in(self, password, **meta):
        return self.client.post(
            "/admin/login/", {"username": "organizer", "password": password}, **meta
        )

    def test_failures_lock_the_username_only_for_the_address_they_came_from(self):
        for _ in range(4):
            self.assertEqual(self.log_in("wrong", REMOTE_ADDR="198.51.100.7").status_code, 200)
        self.assertEqual(self.log_in("wrong", REMOTE_ADDR="198.51.100.7").status_code, 429)
        self.assertEqual(self.log_in("secret", REMOTE_ADDR="198.51.100.7").status_code, 429)
        self.assertEqual(self.log_in("secret", REMOTE_ADDR="203.0.113.9").status_code, 302)

    def test_clients_behind_cidr_or_ipv4_mapped_trusted_proxy_are_counted_separately(self):
        for _ in range(5):
            self.log_in("wrong", HTTP_X_FORWARDED_FOR="198.51.100.7", REMOTE_ADDR=PROXY)
        locked = self.log_in(
            "secret", HTTP_X_FORWARDED_FOR="198.51.100.7", REMOTE_ADDR=f"::ffff:{PROXY}"
        )
        self.assertEqual(locked.status_code, 429)
        # Earlier entries in X-Forwarded-For come from the client and cannot bypass lockout.
        forged = self.log_in(
            "secret", HTTP_X_FORWARDED_FOR="203.0.113.9, 198.51.100.7", REMOTE_ADDR=PROXY
        )
        self.assertEqual(forged.status_code, 429)
        other = self.log_in("secret", HTTP_X_FORWARDED_FOR="203.0.113.9", REMOTE_ADDR=PROXY)
        self.assertEqual(other.status_code, 302)

    def test_x_forwarded_for_from_untrusted_peer_is_ignored_and_logged(self):
        with self.assertLogs("config.proxies", level="WARNING") as logs:
            for index in range(5):
                self.log_in(
                    "wrong",
                    REMOTE_ADDR="198.51.100.7",
                    HTTP_X_FORWARDED_FOR=f"203.0.113.{index}",
                )
        self.assertTrue(any("untrusted_forwarded_for" in entry for entry in logs.output))
        response = self.log_in(
            "secret", REMOTE_ADDR="198.51.100.7", HTTP_X_FORWARDED_FOR="203.0.113.50"
        )
        self.assertEqual(response.status_code, 429)

    @override_settings(
        SECURE_SSL_REDIRECT=True,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    )
    def test_untrusted_peer_cannot_spoof_x_forwarded_proto_to_bypass_https_redirect(self):
        spoofed = self.client.get(
            "/admin/login/",
            REMOTE_ADDR="198.51.100.7",
            HTTP_X_FORWARDED_PROTO="https",
        )
        self.assertEqual(spoofed.status_code, 301)

        trusted = self.client.get(
            "/admin/login/",
            REMOTE_ADDR=PROXY,
            HTTP_X_FORWARDED_PROTO="https",
        )
        self.assertEqual(trusted.status_code, 200)
