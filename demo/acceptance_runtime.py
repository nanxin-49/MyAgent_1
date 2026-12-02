"""Explicitly authorized local real-model acceptance bootstrap; no production imports."""
import argparse
import logging
import os
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--ledger', type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get('CARTCARE_ACCEPTANCE_REAL') != '1':
        raise RuntimeError('Explicit acceptance environment required')
    # User-authorized read: values stay in this child, never printed or exported.
    from dotenv import dotenv_values
    logging.getLogger('dotenv').setLevel(logging.CRITICAL)
    config = dotenv_values(Path(__file__).resolve().parents[1] / '.env')
    model = config.get('ANTHROPIC_MODEL')
    base = config.get('ANTHROPIC_BASE_URL') or ''
    url = urlsplit(base)
    if model != 'deepseek-flash' or url.hostname != 'api.deepseek.com' or url.scheme != 'https' or url.username or url.password or url.query or url.fragment:
        raise RuntimeError('Configured provider does not match approved pricing; stopped')
    key = config.get('ANTHROPIC_API_KEY')
    if not key: raise RuntimeError('Model credentials unavailable')
    os.environ.update(ANTHROPIC_API_KEY=key,ANTHROPIC_BASE_URL=base,ANTHROPIC_MODEL=model)
    from anthropic import AsyncAnthropic
    from demo.acceptance_budget import Ledger, client_factory
    factory = client_factory(Ledger(args.ledger), AsyncAnthropic)
    # Import aliases before patching the SDK so the replacements restore correctly.
    import agents.support_agent
    import mcp.tool_manager
    with patch('dotenv.load_dotenv', return_value=False), patch('dotenv.main.load_dotenv', return_value=False), \
         patch('dotenv.dotenv_values',return_value={}), patch('dotenv.main.dotenv_values',return_value={}), \
         patch('agents.support_agent.AsyncAnthropic',factory), patch('mcp.tool_manager.AsyncAnthropic',factory):
        import uvicorn
        uvicorn.run('api.main:app',host='127.0.0.1',port=args.port,access_log=False)


if __name__ == '__main__': main()
