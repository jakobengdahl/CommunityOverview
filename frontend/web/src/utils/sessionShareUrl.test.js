// covers: frontend/web/src/utils/sessionShareUrl.js
import { describe, it, expect } from 'vitest';
import { sessionShareUrl } from './sessionShareUrl';

describe('sessionShareUrl', () => {
  it('links the session at the app origin and base path, dropping other params', () => {
    const location = { origin: 'https://co.example', pathname: '/app/', search: '?view=x' };
    const url = new URL(sessionShareUrl('1626-9849', location));
    expect(url.origin + url.pathname).toBe('https://co.example/app/');
    expect([...url.searchParams]).toEqual([['session', '1626-9849']]);
  });
});
