from django.test import TestCase, override_settings


class LoginURLTests(TestCase):
    @override_settings(LOGIN_URL="admin:login")
    def test_login_redirects_to_named_pattern(self):
        response = self.client.get("/kmuhelper/login?next=/kmuhelper/")

        self.assertRedirects(
            response, "/admin/login/?next=%2Fkmuhelper%2F", fetch_redirect_response=False
        )

    @override_settings(LOGIN_URL="/custom-login/")
    def test_login_redirects_to_path(self):
        response = self.client.get("/kmuhelper/login?next=/kmuhelper/")

        self.assertRedirects(
            response, "/custom-login/?next=%2Fkmuhelper%2F", fetch_redirect_response=False
        )
