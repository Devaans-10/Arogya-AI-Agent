import os
import shutil
import tempfile
import unittest
import json
from datetime import datetime, timedelta, timezone
from app import create_app
import database as db
import services.gemini_service as gemini

class NutritionAgentTestCase(unittest.TestCase):
    def setUp(self):
        # Override database to an isolated temporary directory database
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, 'test_nutrition_agent.db')
        from config import Config
        self._orig_db = Config.DATABASE
        Config.DATABASE = self.db_path

        # Re-initialize the test database schema
        db.init_db()

        # Force mock mode for Gemini services during testing
        gemini.use_mock = True

        self.app = create_app()
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()
        from config import Config
        Config.DATABASE = self._orig_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_empty_profiles_redirects(self):
        """Verify redirect to /profiles if no family profile exists."""
        response = self.client.get('/', follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertTrue('/profiles' in response.location)

    def test_profile_page_loads(self):
        """Verify profiles manager page loads successfully."""
        response = self.client.get('/profiles')
        self.assertEqual(response.status_code, 200)

    def test_bmi_calculator_math(self):
        """Verify BMI calculation logic and output classifications."""
        payload = {'weight': 70, 'height': 175}
        response = self.client.post('/api/bmi/calculate', 
                                    data=json.dumps(payload), 
                                    content_type='application/json')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data)
        self.assertTrue(data['success'])
        self.assertEqual(data['bmi'], 22.9)
        self.assertEqual(data['category'], 'Normal weight')

    def test_profile_crud_lifecycle(self):
        """Verify profile creation, targets calculation, updates, and deletion."""
        # 1. Create Profile
        payload = {
            'name': 'Test User',
            'age': 30,
            'gender': 'Male',
            'height_cm': 180,
            'weight_kg': 80,
            'activity_level': 'Sedentary',
            'diet_type': 'Vegetarian',
            'allergies': 'Peanuts'
        }
        response = self.client.post('/api/profiles',
                                    data=json.dumps(payload),
                                    content_type='application/json')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data)
        self.assertTrue(data['success'])
        profile_id = data['profile_id']

        # Verify profile is in db and macro calculations occurred (Mifflin BMR = 10*80 + 6.25*180 - 5*30 + 5 = 800+1125-150+5 = 1780. TDEE = 1780*1.2 = 2136)
        profile = db.get_profile(profile_id)
        self.assertIsNotNone(profile)
        self.assertEqual(profile['name'], 'Test User')
        self.assertEqual(profile['target_calories'], 2136)
        self.assertEqual(profile['target_protein'], 107) # (2136 * 0.20) / 4 = 106.8 -> 107
        
        # 2. Update Profile
        payload['weight_kg'] = 75
        response = self.client.post(f'/api/profiles/update/{profile_id}',
                                    data=json.dumps(payload),
                                    content_type='application/json')
        self.assertEqual(response.status_code, 200)
        profile = db.get_profile(profile_id)
        self.assertEqual(profile['weight_kg'], 75)
        self.assertLess(profile['target_calories'], 2136) # Calorie budget should fall as weight decreases

        # 3. Delete Profile
        response = self.client.post(f'/api/profiles/delete/{profile_id}')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(db.get_profile(profile_id))

    def test_mock_gemini_services(self):
        """Verify mock fallbacks for Gemini services operate properly."""
        profile_data = {
            'name': 'Aarav',
            'age': 25,
            'gender': 'Male',
            'height_cm': 170,
            'weight_kg': 65,
            'activity_level': 'Sedentary',
            'diet_type': 'Vegetarian',
            'allergies': ''
        }
        
        # Chat
        chat_resp = gemini.generate_nutrition_chat_response("What is healthy breakfast?", [], profile_data)
        self.assertIn("Aarav", chat_resp)
        self.assertIn("MOCK Mode", chat_resp)
        
        # Meal Planner
        plan = gemini.generate_meal_plan(profile_data, "Weight Loss", "daily")
        self.assertEqual(plan['target_calories'], 1800)
        self.assertTrue(len(plan['days']) == 1)
        self.assertEqual(plan['days'][0]['meals']['breakfast']['name'], "Poha with Roasted Peanuts & Sprouts")

        # Food analyzer
        analysis = gemini.analyze_food_input("I ate 2 rotis")
        self.assertEqual(analysis['calories'], 250)
        self.assertEqual(analysis['protein'], 8.0)

    def test_chat_quota_enforcement_and_402(self):
        """Verify chat quota enforcement: free limit hit returns 402 with upgrade_required."""
        from config import Config
        original_limit = Config.FREE_DAILY_CHAT_LIMIT
        Config.FREE_DAILY_CHAT_LIMIT = 2

        try:
            # Create a test profile
            profile_id = db.create_profile('Quota User', 28, 'Female', 165, 55, 'Sedentary', 'Vegetarian', '')
            
            # Message 1: allowed
            res1 = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': 'Hello message 1'})
            self.assertEqual(res1.status_code, 200)
            data1 = json.loads(res1.data)
            self.assertTrue(data1['success'])
            self.assertEqual(data1['remaining_messages'], 1)
            self.assertFalse(data1['is_paid'])

            # Message 2: allowed (hits limit)
            res2 = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': 'Hello message 2'})
            self.assertEqual(res2.status_code, 200)
            data2 = json.loads(res2.data)
            self.assertEqual(data2['remaining_messages'], 0)

            # Message 3: blocked with HTTP 402
            res3 = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': 'Hello message 3'})
            self.assertEqual(res3.status_code, 402)
            data3 = json.loads(res3.data)
            self.assertEqual(data3['error'], 'upgrade_required')
            self.assertIn('Daily free chat limit reached', data3['message'])

            # Chat page renders the upgrade card when quota is exhausted
            page_res = self.client.get(f'/chat?profile_id={profile_id}')
            self.assertEqual(page_res.status_code, 200)
            self.assertIn(b'chatUpgradeCard', page_res.data)
            self.assertIn(b'Daily Free Chat Limit Reached', page_res.data)
        finally:
            Config.FREE_DAILY_CHAT_LIMIT = original_limit

    def test_paid_user_unlimited_chat(self):
        """Verify paid active subscribers have unlimited chat access with no quota blocks."""
        from config import Config
        original_limit = Config.FREE_DAILY_CHAT_LIMIT
        Config.FREE_DAILY_CHAT_LIMIT = 1

        try:
            profile_id = db.create_profile('Paid User', 32, 'Male', 175, 70, 'Lightly Active', 'Non-Vegetarian', '')

            # Activate subscription for the default owner
            future_end = (datetime.now(timezone.utc) + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
            db.upsert_subscription('default_owner', status='active', current_period_end=future_end)

            # Send multiple messages exceeding free limit
            for i in range(3):
                res = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': f'Paid message {i}'})
                self.assertEqual(res.status_code, 200)
                data = json.loads(res.data)
                self.assertTrue(data['success'])
                self.assertTrue(data['is_paid'])
                self.assertEqual(data['remaining_messages'], -1)
        finally:
            Config.FREE_DAILY_CHAT_LIMIT = original_limit

    def test_upgrade_page_renders_qr_and_upi_details(self):
        """Verify GET /upgrade renders price, QR code image, UPI ID, and UTR form."""
        orig_upi = os.environ.get('UPI_ID')
        orig_payee = os.environ.get('PAYEE_NAME')
        os.environ['UPI_ID'] = 'arogya@okicici'
        os.environ['PAYEE_NAME'] = 'Arogya AI'
        try:
            res = self.client.get('/upgrade')
            self.assertEqual(res.status_code, 200)
            self.assertIn(b'499', res.data)
            self.assertIn(b'data:image/png;base64,', res.data)
            self.assertIn(b'arogya@okicici', res.data)
            self.assertIn(b'name="upi_txn_ref"', res.data)
        finally:
            if orig_upi is None:
                os.environ.pop('UPI_ID', None)
            else:
                os.environ['UPI_ID'] = orig_upi
            if orig_payee is None:
                os.environ.pop('PAYEE_NAME', None)
            else:
                os.environ['PAYEE_NAME'] = orig_payee

    def test_valid_12_digit_utr_accepted(self):
        """Verify a valid 12-digit UTR is accepted and shows Pending verification."""
        res = self.client.post('/upgrade/submit', data={'upi_txn_ref': '412345678901'})
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Pending verification', res.data)

        pending = db.list_pending_payments()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['upi_txn_ref'], '412345678901')
        self.assertEqual(pending[0]['amount_inr'], 499)
        self.assertEqual(pending[0]['status'], 'pending')

    def test_invalid_utr_rejected(self):
        """Verify short, long, or non-numeric UTRs are rejected."""
        invalid_utrs = ['', '12345', '1234567890123', '1234567890ab', 'abcdefghijkl']
        for bad_utr in invalid_utrs:
            res = self.client.post('/upgrade/submit', data={'upi_txn_ref': bad_utr})
            self.assertEqual(res.status_code, 400, f"Expected 400 for UTR {bad_utr!r}")
            self.assertIn(b'12-digit', res.data)

        self.assertEqual(len(db.list_pending_payments()), 0)

    def test_duplicate_utr_rejected(self):
        """Verify submitting a duplicate UTR is rejected with a clear error."""
        res1 = self.client.post('/upgrade/submit', data={'upi_txn_ref': '987654321012'})
        self.assertEqual(res1.status_code, 200)

        res2 = self.client.post('/upgrade/submit', data={'upi_txn_ref': '987654321012'})
        self.assertEqual(res2.status_code, 400)
        self.assertIn(b'already been submitted', res2.data)
        self.assertEqual(len(db.list_pending_payments()), 1)

    def test_pending_payment_does_not_unlock_unlimited_chat(self):
        """Verify pending payment does not bypass the daily free chat limit."""
        from config import Config
        original_limit = Config.FREE_DAILY_CHAT_LIMIT
        Config.FREE_DAILY_CHAT_LIMIT = 1
        try:
            profile_id = db.create_profile('Pending User', 29, 'Female', 162, 56, 'Sedentary', 'Vegetarian', '')
            res_utr = self.client.post('/upgrade/submit', data={'upi_txn_ref': '111222333444'})
            self.assertEqual(res_utr.status_code, 200)
            self.assertEqual(db.get_owner_subscription('default_owner')['status'], 'pending')

            # 1st chat allowed
            r1 = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': 'Msg 1'})
            self.assertEqual(r1.status_code, 200)
            self.assertFalse(json.loads(r1.data)['is_paid'])

            # 2nd chat blocked with 402
            r2 = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': 'Msg 2'})
            self.assertEqual(r2.status_code, 402)
            self.assertEqual(json.loads(r2.data)['error'], 'upgrade_required')
        finally:
            Config.FREE_DAILY_CHAT_LIMIT = original_limit

    def test_approved_payment_unlocks_unlimited_chat(self):
        """Verify approving a pending payment activates Pro for 30 days and unlocks unlimited chat."""
        from config import Config
        original_limit = Config.FREE_DAILY_CHAT_LIMIT
        Config.FREE_DAILY_CHAT_LIMIT = 1
        orig_token = os.environ.get('ADMIN_TOKEN')
        os.environ['ADMIN_TOKEN'] = 'super-secret-admin-token'

        try:
            profile_id = db.create_profile('Approved User', 34, 'Male', 176, 72, 'Moderately Active', 'Vegetarian', '')
            self.client.post('/upgrade/submit', data={'upi_txn_ref': '555666777888'})
            payment_id = db.list_pending_payments()[0]['id']

            approve_res = self.client.post(
                f'/admin/payments/{payment_id}/approve',
                headers={'X-Admin-Token': 'super-secret-admin-token'},
                follow_redirects=True
            )
            self.assertEqual(approve_res.status_code, 200)
            self.assertEqual(len(db.list_pending_payments()), 0)

            sub = db.get_owner_subscription('default_owner')
            self.assertEqual(sub['status'], 'active')
            self.assertIsNotNone(sub['current_period_end'])

            for i in range(3):
                chat_res = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': f'Pro msg {i}'})
                self.assertEqual(chat_res.status_code, 200)
                data = json.loads(chat_res.data)
                self.assertTrue(data['is_paid'])
                self.assertEqual(data['remaining_messages'], -1)
        finally:
            Config.FREE_DAILY_CHAT_LIMIT = original_limit
            if orig_token is None:
                os.environ.pop('ADMIN_TOKEN', None)
            else:
                os.environ['ADMIN_TOKEN'] = orig_token

    def test_expired_subscription_returns_to_free_limit(self):
        """Verify an expired subscription enforces the free daily chat limit again."""
        from config import Config
        original_limit = Config.FREE_DAILY_CHAT_LIMIT
        Config.FREE_DAILY_CHAT_LIMIT = 1

        try:
            profile_id = db.create_profile('Expired User', 30, 'Female', 165, 58, 'Sedentary', 'Vegan', '')
            past_end = (datetime.now(timezone.utc) - timedelta(days=1)).strftime('%Y-%m-%d %H:%M:%S')
            db.upsert_subscription('default_owner', status='active', current_period_end=past_end)

            # First message allowed (free limit = 1), subscription transitions to expired
            r1 = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': 'Msg 1'})
            self.assertEqual(r1.status_code, 200)
            self.assertFalse(json.loads(r1.data)['is_paid'])
            self.assertEqual(db.get_owner_subscription('default_owner')['status'], 'expired')

            # Second message blocked with 402
            r2 = self.client.post('/api/chat', json={'profile_id': profile_id, 'message': 'Msg 2'})
            self.assertEqual(r2.status_code, 402)
            self.assertEqual(json.loads(r2.data)['error'], 'upgrade_required')
        finally:
            Config.FREE_DAILY_CHAT_LIMIT = original_limit

    def test_admin_payments_requires_valid_token(self):
        """Verify /admin/payments and actions return 403 when ADMIN_TOKEN is missing or wrong."""
        orig_token = os.environ.get('ADMIN_TOKEN')
        os.environ['ADMIN_TOKEN'] = 'correct-admin-secret'

        try:
            self.client.post('/upgrade/submit', data={'upi_txn_ref': '222333444555'})
            payment_id = db.list_pending_payments()[0]['id']

            # Missing token -> 403
            res_missing = self.client.get('/admin/payments')
            self.assertEqual(res_missing.status_code, 403)

            # Wrong token -> 403
            res_wrong = self.client.get('/admin/payments?token=wrong-token')
            self.assertEqual(res_wrong.status_code, 403)

            # Approve/Reject without token -> 403
            self.assertEqual(self.client.post(f'/admin/payments/{payment_id}/approve').status_code, 403)
            self.assertEqual(self.client.post(f'/admin/payments/{payment_id}/reject', headers={'X-Admin-Token': 'bad'}).status_code, 403)

            # Correct token -> 200 with pending payment and reminder note
            res_ok = self.client.get('/admin/payments?token=correct-admin-secret')
            self.assertEqual(res_ok.status_code, 200)
            self.assertIn(b'222333444555', res_ok.data)
            self.assertIn(b'UPI app', res_ok.data)

            # Reject works with valid token
            res_reject = self.client.post('/admin/payments/{}/reject'.format(payment_id), data={'token': 'correct-admin-secret'}, follow_redirects=True)
            self.assertEqual(res_reject.status_code, 200)
            self.assertEqual(len(db.list_pending_payments()), 0)
            self.assertEqual(db.get_owner_subscription('default_owner')['status'], 'free')
        finally:
            if orig_token is None:
                os.environ.pop('ADMIN_TOKEN', None)
            else:
                os.environ['ADMIN_TOKEN'] = orig_token

    def test_demo_mode_disabled_by_default(self):
        """Verify Demo Pro endpoints are blocked unless DEMO_MODE=1."""
        orig_demo = os.environ.get('DEMO_MODE')
        os.environ.pop('DEMO_MODE', None)
        try:
            res = self.client.post('/upgrade/demo')
            self.assertEqual(res.status_code, 403)
        finally:
            if orig_demo is not None:
                os.environ['DEMO_MODE'] = orig_demo

    def test_pricing_page_and_medical_disclaimer(self):
        """Verify pricing page loads, links to /upgrade, and displays educational disclaimer."""
        res = self.client.get('/pricing')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Simple, Honest Pricing', res.data)
        self.assertIn(b'href="/upgrade"', res.data)
        self.assertNotIn(b'Customer Portal', res.data)
        self.assertIn(b'not a medical service', res.data)
        self.assertIn(b'not provide medical diagnoses', res.data)


if __name__ == '__main__':
    unittest.main()
