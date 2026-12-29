"""Print the model, reasoning effort and agent transcript ID, using copyable inline code on Telegram."""

import os


if __name__ == '__main__':
    session_id = os.environ.get('CUSTOM_FOOTER_SESSION_ID', '')
    if session_id.strip() and session_id.isprintable() and '`' not in session_id:
        print('::: Session info :::')
        model = os.environ.get('CUSTOM_FOOTER_MODEL', '')
        if model:
            provider = os.environ.get('CUSTOM_FOOTER_PROVIDER', '')
            if provider and not model.startswith(provider + '/'):
                model = f'{provider}/{model}'
            effort = os.environ.get('CUSTOM_FOOTER_REASONING_EFFORT') or 'unknown'
            print(f'{model} ({effort})')
        telegram = os.environ.get('CUSTOM_FOOTER_PLATFORM') == 'telegram'
        print(f'`{session_id}`' if telegram else session_id)
