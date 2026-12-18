import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from tracker.models import Customer
from tracker.roles import TECHNICIAN, set_role

from .models import Bill, Job, VoiceNote


class JobsTests(TestCase):
    def setUp(self):
        self.office = User.objects.create_user('office', password='x')
        self.tech = User.objects.create_user('nikos', password='x')
        self.other = User.objects.create_user('kostas', password='x')
        set_role(self.tech, TECHNICIAN)
        set_role(self.other, TECHNICIAN)
        self.today = timezone.localdate()
        self.mine = Job.objects.create(engineer=self.tech, date=self.today, title='Battery change', price=Decimal('350'))
        self.theirs = Job.objects.create(engineer=self.other, date=self.today, title='Secret job')

    def test_technician_sees_only_his_jobs(self):
        self.client.force_login(self.tech)
        r = self.client.get(reverse('jobs:day', args=[self.today.isoformat()]))
        self.assertContains(r, 'Battery change')
        self.assertNotContains(r, 'Secret job')
        self.assertEqual(self.client.get(reverse('jobs:job', args=[self.theirs.id])).status_code, 404)
        # and he can't look at another engineer's calendar by changing the address
        r = self.client.get(reverse('jobs:month') + f'?engineer={self.other.id}')
        self.assertNotContains(r, 'Secret job')

    def test_office_sees_everyone_and_can_filter(self):
        self.client.force_login(self.office)
        r = self.client.get(reverse('jobs:month'))
        self.assertContains(r, 'Battery change')
        self.assertContains(r, 'Secret job')
        r = self.client.get(reverse('jobs:month') + f'?engineer={self.tech.id}')
        self.assertContains(r, 'Battery change')
        self.assertNotContains(r, 'Secret job')

    def test_voice_text_makes_a_job_and_no_sound_is_kept(self):
        self.client.force_login(self.tech)
        r = self.client.post(reverse('jobs:voice_upload'), {
            'audio': SimpleUploadedFile('voice.webm', b'OggS fake audio', content_type='audio/webm'),
            'transcript': 'Έλεγχος γεννήτριας στο Αίολος\nο πελάτης πληρώνει αύριο',
            'date': self.today.isoformat(), 'job': 'new'})
        self.assertEqual(r.status_code, 200, r.content)
        job = Job.objects.get(title='Έλεγχος γεννήτριας στο Αίολος')
        self.assertEqual((job.engineer, job.status), (self.tech, Job.DONE))
        self.assertIn('πληρώνει αύριο', job.notes)
        self.assertEqual(r.json()['url'], reverse('jobs:job', args=[job.id]))
        self.assertFalse(VoiceNote.objects.exists())  # the text went into the job; nothing else stored

    def test_day_note_is_private_to_its_engineer(self):
        self.client.force_login(self.tech)
        r = self.client.post(reverse('jobs:voice_upload'), {
            'transcript': 'Παραγγελία φίλτρων', 'date': self.today.isoformat(), 'job': 'none'})
        self.assertEqual(r.json()['url'], reverse('jobs:day', args=[self.today.isoformat()]))
        note = VoiceNote.objects.get()
        self.assertEqual((note.engineer, note.transcript), (self.tech, 'Παραγγελία φίλτρων'))
        self.assertContains(self.client.get(reverse('jobs:day', args=[self.today.isoformat()])), 'Παραγγελία φίλτρων')
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(reverse('jobs:voice_delete', args=[note.id])).status_code, 404)

    def test_voice_note_can_be_added_to_an_existing_job(self):
        self.client.force_login(self.tech)
        self.client.post(reverse('jobs:voice_upload'), {'transcript': 'Also checked the alternator', 'job': str(self.mine.id),
                                                        'date': self.today.isoformat()})
        self.mine.refresh_from_db()
        self.assertIn('alternator', self.mine.notes)
        # but not to someone else's job
        r = self.client.post(reverse('jobs:voice_upload'), {'transcript': 'x', 'job': str(self.theirs.id), 'date': self.today.isoformat()})
        self.assertEqual(r.status_code, 404)

    def test_empty_text_is_refused(self):
        self.client.force_login(self.tech)
        r = self.client.post(reverse('jobs:voice_upload'), {'transcript': '   ', 'date': self.today.isoformat()})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Job.objects.count(), 2)

    def test_job_form_links_client_and_technician_cannot_mark_himself_paid(self):
        Customer.objects.create(name='BLUE STAR FERRIES')
        self.client.force_login(self.tech)
        self.client.post(reverse('jobs:job', args=[self.mine.id]), {
            'title': 'Battery change', 'date': self.today.isoformat(), 'status': 'DONE', 'client': 'blue star ferries',
            'price': '350,50', 'fee': '80', 'fee_paid_on': self.today.isoformat()})
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.customer.name, 'BLUE STAR FERRIES')
        self.assertEqual(self.mine.price, Decimal('350.50'))
        self.assertIsNone(self.mine.fee_paid_on)

    def test_reminders_and_sidebar_count(self):
        yesterday = self.today - datetime.timedelta(days=1)
        Job.objects.create(engineer=self.tech, date=yesterday - datetime.timedelta(days=9), title='Old job', status=Job.DONE,
                           price=Decimal('100'), payment_due=yesterday)
        Bill.objects.create(engineer=self.tech, due_date=yesterday, title='Rent', amount=Decimal('500'))
        Bill.objects.create(engineer=self.other, due_date=yesterday, title='Not his')
        self.client.force_login(self.tech)
        r = self.client.get(reverse('jobs:month'))
        self.assertContains(r, 'Old job')
        self.assertContains(r, 'Rent')
        self.assertNotContains(r, 'Not his')
        # today's scheduled job + overdue client payment + overdue bill
        self.assertEqual(r.context['nav_counts']['jobs_urgent'], 3)

    def test_quick_buttons(self):
        self.client.force_login(self.tech)
        self.client.post(reverse('jobs:job_action', args=[self.mine.id]), {'do': 'client_paid'})
        self.client.post(reverse('jobs:job_action', args=[self.mine.id]), {'do': 'done'})
        self.mine.refresh_from_db()
        self.assertEqual((self.mine.client_paid_on, self.mine.status), (self.today, Job.DONE))
        self.assertEqual(self.client.post(reverse('jobs:job_action', args=[self.theirs.id]), {'do': 'delete'}).status_code, 404)
        self.assertTrue(Job.objects.filter(pk=self.theirs.pk).exists())
