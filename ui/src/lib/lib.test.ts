import { describe, expect, it } from 'vitest';

import { toRfc3339 } from '../api/hooks';
import { behindWords } from './behind';
import { formatDuration, formatPercent, formatRelative, formatTimestamp, minorOf } from './format';
import { assessmentHref, findingHref, mapHref, mapPartOf, nodeHref } from './links';
import { nodeNameOf, objectKeyLabel, objectRefKey, objectRefLabel, parseObjectKey } from './objects';

describe('format', () => {
  it('formats timestamps in UTC and rejects junk', () => {
    expect(formatTimestamp('2026-12-15T13:47:49Z')).toBe('2026-12-15 13:47:49 UTC');
    expect(formatTimestamp('2026-12-15T15:47:49+02:00')).toBe('2026-12-15 13:47:49 UTC');
    expect(formatTimestamp('nope')).toBeNull();
    expect(formatTimestamp(null)).toBeNull();
  });

  it('formats durations and relative times', () => {
    expect(formatDuration(7.9)).toBe('7 s');
    expect(formatDuration(185)).toBe('3 min');
    expect(formatDuration(7_300)).toBe('2 h');
    expect(formatDuration(200_000)).toBe('2 d');
    const now = Date.parse('2026-12-15T12:00:00Z');
    expect(formatRelative('2026-12-15T11:59:53Z', now)).toBe('7 s ago');
    expect(formatRelative('2026-12-15T12:00:05Z', now)).toBe('just now');
  });

  it('formats ratios as percentages', () => {
    expect(formatPercent(1)).toBe('100%');
    expect(formatPercent(0.98)).toBe('98%');
    expect(formatPercent(0.985)).toBe('98.5%');
    expect(formatPercent(0)).toBe('0%');
  });

  it('reads the minor version of 1.x versions', () => {
    expect(minorOf('v1.31.2')).toBe(31);
    expect(minorOf('1.24')).toBe(24);
    expect(minorOf('v1.29.0-eks-1234')).toBe(29);
    expect(minorOf('2.0')).toBeNull();
    expect(minorOf(null)).toBeNull();
  });

  it('writes RFC 3339 without milliseconds, as core stores timestamps', () => {
    expect(toRfc3339(new Date('2026-12-15T13:47:49.123Z'))).toBe('2026-12-15T13:47:49Z');
  });
});

describe('objects', () => {
  it('parses core object keys', () => {
    expect(parseObjectKey('apps/Deployment/shop/web')).toEqual({ group: 'apps', kind: 'Deployment', namespace: 'shop', name: 'web' });
    expect(parseObjectKey('/Node//cp-1')).toEqual({ group: '', kind: 'Node', namespace: '', name: 'cp-1' });
    expect(parseObjectKey('garbage')).toBeNull();
  });

  it('labels keys and refs like core timeline titles', () => {
    expect(objectKeyLabel('apps/Deployment/shop/web')).toBe('Deployment shop/web');
    expect(objectKeyLabel('/Node//cp-1')).toBe('Node cp-1');
    expect(objectRefLabel({ apiVersion: 'v1', kind: 'Node', namespace: null, name: 'cp-1' })).toBe('Node cp-1');
  });

  it('recognises core Nodes only', () => {
    expect(nodeNameOf('/Node//cp-1')).toBe('cp-1');
    expect(nodeNameOf('example.io/Node//cp-1')).toBeNull();
    expect(nodeNameOf({ apiVersion: 'v1', kind: 'Node', name: 'w-1' })).toBe('w-1');
    expect(nodeNameOf({ apiVersion: 'v1', kind: 'Pod', namespace: 'a', name: 'w-1' })).toBeNull();
  });
});

describe('links', () => {
  it('encodes ids', () => {
    expect(findingHref('f_1')).toBe('/findings/f_1');
    expect(nodeHref('a b', 'findings')).toBe('/nodes/a%20b#findings');
    expect(assessmentHref('to-1-24')).toBe('/readiness?assessment=to-1-24');
  });
});

describe('a cluster that core cannot follow', () => {
  it('is said with since when, and with what', () => {
    const since = '2026-12-28T10:52:07Z';
    expect(behindWords({ since, all: true, resources: [] })).toEqual({
      title: 'Kubernetes does not answer',
      body: 'The dashboard shows the cluster as it was at 2026-12-28 10:52:07 UTC. KubePulse keeps trying.',
    });
    expect(behindWords({ since, all: false, resources: ['deployments.apps', 'pods', 'widgets.example.com'] })).toEqual({
      title: 'KubePulse cannot follow all of the cluster',
      body: 'The dashboard shows these as they were at 2026-12-28 10:52:07 UTC: Deployments, Pods and widgets.example.com. KubePulse keeps trying.',
    });
  });
});

describe('the part of the map that shows an object', () => {
  it.each([
    ['/Node//cp-1', 'node:cp-1'],
    ['/Pod/shop/web-1', 'pod:shop/web-1'],
    ['apps/Deployment/shop/web', 'app:apps/Deployment/shop/web'],
    ['batch/CronJob/data/nightly', 'app:batch/CronJob/data/nightly'],
    ['/Service/shop/web', 'way:/Service/shop/web'],
    ['networking.k8s.io/Ingress/shop/shop', 'way:networking.k8s.io/Ingress/shop/shop'],
    ['policy/PodDisruptionBudget/shop/web', 'guard:policy/PodDisruptionBudget/shop/web'],
  ])('%s is %s', (key, part) => {
    expect(mapPartOf(key)).toBe(part);
  });

  it('is a setting when a finding says which nodes it picks', () => {
    const peer = 'crd.projectcalico.org/BGPPeer//peer-with-route-reflectors';
    expect(mapPartOf(peer)).toBeNull();
    expect(mapPartOf(peer, true)).toBe(`setting:${peer}`);
    expect(mapPartOf('/ConfigMap/shop/settings')).toBeNull();
    expect(mapPartOf('garbage', true)).toBeNull();
  });

  it('has an address that stays readable', () => {
    expect(mapHref('app:apps/Deployment/shop/web')).toBe('/map?pick=app:apps/Deployment/shop/web');
  });

  it('starts from the reference of a finding', () => {
    expect(objectRefKey({ apiVersion: 'policy/v1', kind: 'PodDisruptionBudget', namespace: 'shop', name: 'web' })).toBe('policy/PodDisruptionBudget/shop/web');
    expect(objectRefKey({ apiVersion: 'v1', kind: 'Node', namespace: null, name: 'cp-1' })).toBe('/Node//cp-1');
  });
});
