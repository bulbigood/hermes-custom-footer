"""Print the agent transcript ID, using copyable inline code on Telegram."""

import os


if __name__ == '__main__':
    session_id = os.environ.get('CUSTOM_FOOTER_SESSION_ID', '')
    if session_id.strip() and session_id.isprintable() and '`' not in session_id:
        telegram = os.environ.get('CUSTOM_FOOTER_PLATFORM') == 'telegram'
        print('Session:', f'`{session_id}`' if telegram else session_id)
