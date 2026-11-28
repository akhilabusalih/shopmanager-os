"""Measure startup against an isolated MongoDB database; never profile store records."""
import asyncio
import contextlib
import io
import json
import logging
import sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main():
    begin = perf_counter()
    from backend.main import app, lifespan
    from backend.config.settings import get_settings
    from backend.config.database import get_database, get_mongo_client, close_database_connection
    from backend.modules.auth.service import AuthService
    from backend.modules.settings.repository import SettingsRepository
    from backend.modules.settings.service import DEFAULT_SETTINGS
    import httpx
    import backend.main as application
    imports_ms = (perf_counter() - begin) * 1000
    logging.disable(logging.CRITICAL)
    settings = get_settings()
    original = settings.MONGODB_DATABASE
    name = 'shopmanager_startup_profile_' + uuid4().hex
    settings.MONGODB_DATABASE = name
    results = {'import_ms': imports_ms, 'lifespan': [], 'api': {}}
    try:
        for mode in ['new_database', 'existing_database']:
            phases = {}
            originals = {}
            for function in ['verify_database_connection', 'init_db_indexes']:
                original_function = getattr(application, function)
                originals[function] = original_function
                async def timed(*args, _function=original_function, _name=function, **kwargs):
                    start = perf_counter()
                    try:
                        return await _function(*args, **kwargs)
                    finally:
                        phases[_name] = (perf_counter() - start) * 1000
                setattr(application, function, timed)
            start = perf_counter()
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    async with lifespan(app):
                        results['lifespan'].append({'mode': mode, 'ready_ms': (perf_counter() - start) * 1000, **phases})
                        if mode == 'existing_database':
                            result = await AuthService(get_database()).setup_initial_user('profile-operator', 'profile-passcode')
                            await SettingsRepository(get_database()).save_settings(DEFAULT_SETTINGS)
                            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://profile', headers={'Authorization': f'Bearer {result.access_token}'}) as client:
                                for path in ['/api/health', '/api/auth/setup-status', '/api/auth/validate-session', '/api/settings', '/api/analytics/summary?period=today', '/api/analytics/summary?period=all', '/api/products', '/api/invoices?per_page=8', '/api/auth/bootstrap', '/api/analytics/dashboard']:
                                    measurements = []
                                    for _ in range(5):
                                        t = perf_counter()
                                        response = await client.get(path)
                                        measurements.append({'ms': (perf_counter() - t)*1000, 'status': response.status_code})
                                    results['api'][path] = measurements
            finally:
                for key, value in originals.items():
                    setattr(application, key, value)
    finally:
        assert name.startswith('shopmanager_startup_profile_')
        await get_mongo_client().drop_database(name)
        await close_database_connection()
        settings.MONGODB_DATABASE = original
    output = Path('test-results/startup')
    output.mkdir(parents=True, exist_ok=True)
    label = sys.argv[1] if len(sys.argv) > 1 else 'baseline'
    (output / f'{label}-backend.json').write_text(json.dumps(results, indent=2), encoding='utf8')
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
