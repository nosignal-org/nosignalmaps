import assert from 'node:assert/strict';
import test from 'node:test';
import {
  isAirGapQueryParam,
  shouldEnableOnlineOsmStarter,
} from '../src/tools/osm_starter_basemap';

test('Online OSM Starter gate enables ONLY when online, 0 offline packs, and not air-gapped', () => {
  assert.equal(
    shouldEnableOnlineOsmStarter({
      hasOfflineMapPacks: false,
      online: true,
      search: '',
      userAirGap: false,
    }),
    true,
  );

  // Disabled when offline packs are mounted
  assert.equal(
    shouldEnableOnlineOsmStarter({
      hasOfflineMapPacks: true,
      online: true,
      search: '',
      userAirGap: false,
    }),
    false,
  );

  // Disabled when offline
  assert.equal(
    shouldEnableOnlineOsmStarter({
      hasOfflineMapPacks: false,
      online: false,
      search: '',
      userAirGap: false,
    }),
    false,
  );

  // Disabled when ?airgap=1 or ?offline=1 is set
  assert.equal(isAirGapQueryParam('?airgap=1'), true);
  assert.equal(isAirGapQueryParam('?offline=1'), true);
  assert.equal(isAirGapQueryParam('?catalog=1'), false);
  assert.equal(
    shouldEnableOnlineOsmStarter({
      hasOfflineMapPacks: false,
      online: true,
      search: '?airgap=1',
      userAirGap: false,
    }),
    false,
  );

  // Disabled when user toggles Air-Gap Off
  assert.equal(
    shouldEnableOnlineOsmStarter({
      hasOfflineMapPacks: false,
      online: true,
      search: '',
      userAirGap: true,
    }),
    false,
  );
});
