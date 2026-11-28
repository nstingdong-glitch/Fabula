import unittest
from unittest.mock import patch

from chatlocal import message_sender, onebot
from chatlocal.message_sender import QQSender, SendError

URL = 'http://127.0.0.1:8909'
TARGET = dict(platform='qq', conversation_id='111:group:222', conversation='合成测试群')


class FakeResponse:
    content = b'{}'

    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return dict(status='ok', retcode=0, data=self.data)


class FakeNode:
    """A OneBot node whose logged-in account depends on the presented token."""

    def __init__(self):
        self.tokens = []

    def post(self, url, json=None, headers=None):
        token = self.tokens.append(headers.get('Authorization')) or headers.get('Authorization')
        account = 111 if token == 'Bearer old' else 222
        if url.endswith('get_login_info'):
            return FakeResponse(dict(user_id=account))
        if url.endswith('get_group_info'):
            return FakeResponse(dict(group_id=json['group_id'], group_name='合成测试群'))
        raise AssertionError(url)


class OneBotReadCacheTest(unittest.TestCase):
    def setUp(self):
        onebot._READ_CACHE.clear()
        self.addCleanup(onebot._READ_CACHE.clear)
        self.node = FakeNode()
        patcher = patch.object(message_sender, '_pooled_client', return_value=self.node)
        patcher.start()
        self.addCleanup(patcher.stop)

    def sender(self, token):
        return QQSender(config=dict(REPLY_ONEBOT_URL=URL, REPLY_ONEBOT_TOKEN=token))

    def test_same_credentials_are_served_from_the_cache(self):
        first = self.sender('old').check_target(TARGET)
        second = self.sender('old').check_target(TARGET)
        self.assertEqual((first['account'], second['account']), ('111', '111'))
        # One login lookup and one group lookup in total; nothing for the second send.
        self.assertEqual(self.node.tokens, ['Bearer old', 'Bearer old'])

    def test_another_token_is_not_answered_from_the_previous_account(self):
        self.sender('old').check_target(TARGET)
        with self.assertRaises(SendError) as raised:
            self.sender('new').check_target(TARGET)
        self.assertIn('登录账号', str(raised.exception))
        # The new token asked the node for its own login instead of reusing the old account.
        self.assertEqual(self.node.tokens, ['Bearer old', 'Bearer old', 'Bearer new'])

    def test_connection_change_drops_cached_lookups(self):
        self.sender('old').check_target(TARGET)
        onebot.invalidate_availability()
        self.sender('old').check_target(TARGET)
        self.assertEqual(self.node.tokens, ['Bearer old'] * 4)

    def test_cache_key_separates_credentials_only(self):
        old = onebot._read_cache_key(URL, 'get_login_info', {}, 'old')
        self.assertNotEqual(old, onebot._read_cache_key(URL, 'get_login_info', {}, 'new'))
        self.assertEqual(old[1:], ('get_login_info', ''))
        self.assertEqual(onebot._read_cache_key(URL, 'get_login_info', {}),
                         onebot._read_cache_key(URL, 'get_login_info', {}, ''))


if __name__ == '__main__':
    unittest.main()
