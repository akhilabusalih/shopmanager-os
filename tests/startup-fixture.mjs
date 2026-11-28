/** Deterministic browser-only API fixture; never connects to a store database. */
export const settings = {
  shop: {businessName: 'Startup Test Shop', ownerName: 'Test Operator'},
  security: {autoLock: 'never', requirePasswordOnStartup: false},
  productDefaults: {lowStockThreshold: 10},
};
export async function mockStartupApi(page, {delay = 250, session = 'valid', failPath, neverPath, pathDelays = {}} = {}) {
  const calls = [];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api', '');
    calls.push(path);
    if (path === neverPath) return; // a pending request for timeout tests
    await new Promise(resolve => setTimeout(resolve, pathDelays[path] ?? delay));
    if (path === failPath) return route.fulfill({status:503, json:{error:'Test backend unavailable'}});
    if (path === '/auth/bootstrap') {
      if (session === 'expired') return route.fulfill({status:401, json:{error:'Session expired'}});
      return route.fulfill({json:{needs_setup:session === 'setup', valid: !['setup','anonymous'].includes(session), locked:session === 'locked', user: {username:'operator'}, settings:session === 'locked' ? null : settings}});
    }
    if (path === '/auth/setup-status') return route.fulfill({json:{needs_setup:session === 'setup'}});
    if (path === '/auth/setup') return route.fulfill({json:{access_token:'new-test-token', user:{username:'operator'}, recovery_key:'TEST-RECOVERY-KEY'}});
    if (path === '/auth/validate-session') {
      if (session === 'expired') return route.fulfill({status:401, json:{error:'Session expired'}});
      return route.fulfill({json:{valid:true, locked:session === 'locked', user:{id:'test', username:'operator'}}});
    }
    if (path === '/settings') return route.fulfill({json:{settings}});
    if (path === '/analytics/dashboard') return route.fulfill({json:{
      today: summary(), all_time: summary(), low_stock_count: 0, recent_invoices: [], shop: settings.shop,
    }});
    if (path.startsWith('/analytics/summary')) return route.fulfill({json:summary()});
    if (path === '/invoices') return route.fulfill({json:{items:[], total:0, total_pages:0}});
    if (path === '/products') return route.fulfill({json:[]});
    return route.fulfill({status:404, json:{error:`Unexpected fixture request: ${path}`}});
  });
  return calls;
}
function summary() {
  return {total_revenue:123, total_invoices:1, customer_count:1, average_invoice_value:123, total_gst_collected:0};
}

export async function installStartupProbe(page, authenticated = true) {
  await page.addInitScript(({authenticated}) => {
    if (authenticated) {
      localStorage.setItem('shopmanager_token', 'browser-test-token');
      sessionStorage.setItem('startup_authenticated', 'true');
    }
    window.__startupProbe = {firstFeedback: null};
    const observe = () => {
      const root = document.getElementById('root');
      if ((root?.children.length || document.getElementById('startup-shell')) && window.__startupProbe.firstFeedback === null) {
        window.__startupProbe.firstFeedback = performance.now();
      }
    };
    new MutationObserver(observe).observe(document, {childList:true, subtree:true});
  }, {authenticated});
}
