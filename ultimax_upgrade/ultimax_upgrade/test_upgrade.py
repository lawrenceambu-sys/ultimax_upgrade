"""Regression tests for new navigation, scoped register search and CSV."""
import unittest
import test_app
_Base = test_app.DocketAppTests

class UpgradeTests(unittest.TestCase):
    setUp = _Base.setUp
    tearDown = _Base.tearDown
    csrf_token = _Base.csrf_token
    sign_in = _Base.sign_in
    sample_docket = _Base.sample_docket
    add_active_account = _Base.add_active_account
    def test_upgrade_navigation_and_search(self):
        token=self.sign_in()
        self.assertIn(b'My assigned tasks',self.client.get('/').data)
        self.assertEqual(self.client.get('/help').status_code,200)
        payload=self.sample_docket()
        payload['clientDetails']['clientName']='Unique Export Client'
        self.assertEqual(self.client.post('/api/dockets',json=payload,headers={'X-CSRF-Token':token}).status_code,201)
        self.assertIn(b'Unique Export Client',self.client.get('/billing?q=Unique+Export').data)
        self.assertNotIn(b'Unique Export Client',self.client.get('/billing?q=absent').data)
        self.assertNotIn(b'Unique Export Client',self.client.get('/billing?status=mine').data)
        export=self.client.get('/billing?format=csv&q=Unique+Export')
        self.assertEqual(export.status_code,200)
        self.assertIn(b'Unique Export Client',export.data)
        self.assertIn('text/csv',export.content_type)
        self.add_active_account('scope@example.test','scope-password')
        staff=self.app.test_client()
        self.sign_in('scope@example.test','scope-password',client=staff)
        self.assertNotIn(b'Unique Export Client',staff.get('/billing?format=csv').data)
        self.assertNotIn(b'Manage users',staff.get('/').data)
        self.assertEqual(staff.get('/admin/users').status_code,403)
    def test_upgrade_security_headers(self):
        headers=self.client.get('/login').headers
        self.assertEqual(headers['X-Frame-Options'],'DENY')
        self.assertIn("frame-ancestors 'none'",headers['Content-Security-Policy'])
        self.assertEqual(headers['Referrer-Policy'],'no-referrer')

del _Base
