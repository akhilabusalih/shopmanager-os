import { readFile, writeFile } from 'node:fs/promises';

const baseline = JSON.parse(await readFile('docs/startup-baseline.json', 'utf8'));
const median = values => [...values].sort((a,b) => a-b)[Math.floor(values.length/2)];
const comparisons = [];
for (const mode of ['development', 'production']) {
  const after = JSON.parse(await readFile(`test-results/startup/after-${mode === 'development' ? 'dev' : 'prod'}.json`, 'utf8'));
  for (const before of baseline.cases.filter(c => c.mode === mode)) {
    const samples = after.filter(r => r.fontsDelay === before.font_delay_ms && r.navigation === before.navigation);
    if (samples.length !== 3 || samples.some(r => r.errors.length)) throw new Error('Incomplete benchmark: ' + mode);
    comparisons.push({mode, font_delay_ms: before.font_delay_ms, navigation: before.navigation,
      browser: samples[0].browserVersion,
      before: {fcp_ms: median(before.fcp_ms), dashboard_data_ms: median(before.dashboard_data_ms), api_requests:8},
      after: {fcp_ms: median(samples.map(r => r.fcp)), dashboard_data_ms: median(samples.map(r => r.dashboardData)), api_requests: samples[0].calls.length},
      after_samples: samples.map(r => ({run:r.run, fcp_ms:r.fcp, dashboard_data_ms:r.dashboardData, first_feedback_dom_ms:r.firstFeedback})),
    });
  }
}
await writeFile('docs/startup-comparison.json', JSON.stringify({api_delay_ms:250, comparisons}, null, 2) + '\n');
console.table(comparisons.map(c => ({mode:c.mode, fonts:c.font_delay_ms, nav:c.navigation,
  beforeFCP:c.before.fcp_ms, afterFCP:c.after.fcp_ms,
  beforeData:Math.round(c.before.dashboard_data_ms), afterData:Math.round(c.after.dashboard_data_ms),
  requests:`${c.before.api_requests} -> ${c.after.api_requests}`,
})));
