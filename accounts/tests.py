import os
import subprocess
import sys
import time
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from tracker.models import ActivityLog
from tracker.roles import set_role

from . import guard, totp
from .models import Attempts, TwoFactor

PW = 'pw-for-tests-123'


def now_code(secret, shift=0):
    return totp.code_at(secret, int(time.time()) // 30 + shift)


class TotpTests(SimpleTestCase):
    def test_codes_match_the_standard(self):
        """Test values from RFC 6238, appendix B (last 6 digits)."""
        secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
        for seconds, code in ((59, '287082'), (1111111109, '081804'), (1234567890, '005924'), (20000000000, '353130')):
            self.assertEqual(totp.code_at(secret, seconds // 30), code)

    def test_odd_input_is_refused(self):
        for code in ('', '12345', 'abcdef', '１２３４５６', '1234567'):
            self.assertIsNone(totp.matching_step(totp.new_secret(), code))


class Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('boss', password=PW)

    def sign_in(self, client=None, password=PW, name='boss', **extra):
        return (client or self.client).post(reverse('login'), {'username': name, 'password': password}, **extra)

    def is_in(self, client=None):
        return (client or self.client).get(reverse('app_hub')).status_code == 200

    def turn_on(self):
        codes, hashes = totp.new_recovery_codes()
        self.two = TwoFactor.objects.create(user=self.user, secret=totp.new_secret(), recovery=hashes)
        return codes


class LockTests(Base):
    def test_changing_address_gives_no_extra_guesses(self):
        for i in range(5):
            self.sign_in(password='wrong', REMOTE_ADDR=f'10.0.0.{i}')
        self.assertEqual(self.sign_in(REMOTE_ADDR='10.0.0.99').status_code, 429)
        self.assertFalse(self.is_in())
        self.assertEqual(ActivityLog.objects.filter(action='sign_in_locked').count(), 1)

    def test_a_stranger_cannot_lock_out_a_known_browser(self):
        self.sign_in()
        self.client.post(reverse('logout'))
        for _i in range(8):
            self.sign_in(Client(), password='wrong')
        self.assertEqual(self.sign_in(Client()).status_code, 429)
        self.sign_in()
        self.assertTrue(self.is_in())

    def test_lock_ends_after_15_minutes(self):
        for _i in range(7):
            self.sign_in(password='wrong')
        Attempts.objects.update(since=timezone.now() - timedelta(minutes=16))
        self.sign_in()
        self.assertTrue(self.is_in())

    def test_one_address_cannot_try_many_accounts(self):
        for i in range(30):
            self.sign_in(Client(), password='x', name=f'user{i}')
        self.assertEqual(self.sign_in().status_code, 429)

    def test_forwarded_for_is_not_trusted(self):
        request = RequestFactory().get('/', HTTP_X_FORWARDED_FOR='1.1.1.1', HTTP_CF_CONNECTING_IP='2.2.2.2')
        with mock.patch.dict(os.environ, {'RENDER': 'true'}):
            self.assertEqual(guard.address(request), '2.2.2.2')


class TwoStepTests(Base):
    def test_password_alone_is_not_enough(self):
        self.turn_on()
        self.assertRedirects(self.sign_in(), reverse('sign_in_code'))
        self.assertFalse(self.is_in())
        self.client.post(reverse('sign_in_code'), {'code': '000000'})
        self.assertFalse(self.is_in())
        self.client.post(reverse('sign_in_code'), {'code': now_code(self.two.secret)})
        self.assertTrue(self.is_in())

    def test_a_code_works_once(self):
        self.turn_on()
        code = now_code(self.two.secret)
        self.assertEqual(totp.use_code(self.user, code), 'phone')
        self.assertIsNone(totp.use_code(self.user, code))

    def test_recovery_code_works_once(self):
        code = self.turn_on()[0]
        self.sign_in()
        self.client.post(reverse('sign_in_code'), {'code': code.lower()})
        self.assertTrue(self.is_in())
        self.assertIsNone(totp.use_code(self.user, code))
        self.assertEqual(len(TwoFactor.objects.get().recovery), 7)

    def test_codes_are_limited(self):
        self.turn_on()
        self.sign_in()
        for _i in range(5):
            self.client.post(reverse('sign_in_code'), {'code': '000000'})
        page = self.client.post(reverse('sign_in_code'), {'code': now_code(self.two.secret)})
        self.assertEqual(page.status_code, 429)
        self.assertFalse(self.is_in())

    def test_first_step_expires(self):
        self.turn_on()
        self.sign_in()
        with mock.patch('accounts.views.time.time', return_value=time.time() + 301):
            self.assertRedirects(self.client.post(reverse('sign_in_code'), {'code': now_code(self.two.secret)}), reverse('login'))
        self.assertFalse(self.is_in())

    def test_remembered_device_skips_the_code_until_password_changes(self):
        self.turn_on()
        self.sign_in()
        self.client.post(reverse('sign_in_code'), {'code': now_code(self.two.secret), 'remember': '1'})
        self.client.post(reverse('logout'))
        self.sign_in()
        self.assertTrue(self.is_in())
        self.client.post(reverse('logout'))
        self.user.set_password('another-pw-for-tests')
        self.user.save()
        self.assertRedirects(self.sign_in(password='another-pw-for-tests'), reverse('sign_in_code'))

    def test_not_remembered_device_asks_again(self):
        self.turn_on()
        self.sign_in()
        self.client.post(reverse('sign_in_code'), {'code': now_code(self.two.secret)})
        self.client.post(reverse('logout'))
        self.assertRedirects(self.sign_in(), reverse('sign_in_code'))

    def test_set_up_needs_code_and_password(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse('two_step'))
        self.assertContains(page, '<svg')
        secret = self.client.session['two_step_new']
        for data in ({'code': '000000', 'password': PW}, {'code': now_code(secret), 'password': 'wrong'}):
            self.client.post(reverse('two_step'), {'action': 'on', **data})
            self.assertFalse(TwoFactor.objects.exists())
        page = self.client.post(reverse('two_step'), {'action': 'on', 'code': now_code(secret), 'password': PW})
        self.assertEqual(len(page.context['codes']), 8)
        self.assertNotIn(page.context['codes'][0], str(TwoFactor.objects.get().recovery))
        self.assertNotContains(self.client.get(reverse('two_step')), secret)

    def test_turning_off_needs_the_password(self):
        self.turn_on()
        self.client.force_login(self.user)
        self.client.post(reverse('two_step'), {'action': 'off', 'password': 'wrong'})
        self.assertTrue(TwoFactor.objects.exists())
        self.client.post(reverse('two_step'), {'action': 'off', 'password': PW})
        self.assertFalse(TwoFactor.objects.exists())

    def test_only_an_admin_resets_a_lost_phone_and_not_their_own(self):
        self.turn_on()
        other = User.objects.create_user('office', password=PW)
        set_role(other, 'Office')
        data = {'action': 'reset_two_step', 'user_id': self.user.pk}
        self.client.force_login(other)
        self.client.post(reverse('team'), data)
        self.client.force_login(self.user)
        self.client.post(reverse('team'), data)
        self.assertTrue(TwoFactor.objects.exists())
        set_role(other, 'Admin')
        self.client.force_login(other)
        self.client.post(reverse('team'), data)
        self.assertFalse(TwoFactor.objects.exists())

    @override_settings(REQUIRE_2FA=True)
    def test_required_two_step(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(reverse('app_hub')), reverse('two_step'))
        self.turn_on()
        self.assertTrue(self.is_in())


class SiteTests(Base):
    def test_admin_has_no_login_of_its_own(self):
        for path in ('/admin/', '/admin/login/'):
            self.assertIn('/login/?next=', self.client.get(path)['Location'])
            self.assertIn('/login/?next=', self.client.post(path, {'username': 'boss', 'password': PW})['Location'])
        self.assertFalse(self.is_in())
        self.client.force_login(User.objects.create_user('tech', password=PW))
        self.client.post('/admin/login/', {'username': 'boss', 'password': PW})
        self.assertEqual(self.client.get('/admin/', follow=True).redirect_chain[-1][0], reverse('app_hub'))
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/admin/').status_code, 200)

    def test_next_cannot_lead_to_another_site(self):
        self.turn_on()
        self.client.post(reverse('login'), {'username': 'boss', 'password': PW, 'next': 'https://evil.example/'})
        response = self.client.post(reverse('sign_in_code'), {'code': now_code(self.two.secret)})
        self.assertRedirects(response, reverse('app_hub'))

    def test_password_change_signs_out_other_devices(self):
        other = Client()
        self.sign_in(other)
        self.sign_in()
        self.client.post(reverse('password_change'), {'old_password': PW, 'new_password1': 'a-new-long-pass-9', 'new_password2': 'a-new-long-pass-9'})
        self.assertTrue(self.is_in())
        self.assertFalse(self.is_in(other))

    def test_healthz_leaves_the_database_asleep(self):
        with self.assertNumQueries(0):
            self.client.get('/healthz/')

    def test_policy_header(self):
        self.assertIn("connect-src 'self'", self.client.get(reverse('login'))['Content-Security-Policy'])

    def test_server_does_not_start_without_a_key(self):
        env = {**os.environ, 'RENDER': 'true', 'SECRET_KEY': ''}
        run = subprocess.run([sys.executable, '-c', 'import core.settings'], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('Set SECRET_KEY', run.stderr)
