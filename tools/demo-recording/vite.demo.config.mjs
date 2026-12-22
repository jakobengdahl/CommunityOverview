// The web app's own Vite config with its dev proxy pointed at the demo
// backend, so recordings run beside a dev server on the usual ports. Loaded
// with `--configLoader native` so its imports resolve from frontend/web.
import { fileURLToPath } from 'node:url';
import base from '../../frontend/web/vite.config.js';

const target = `http://127.0.0.1:${process.env.DEMO_BACKEND_PORT}`;

export default {
  ...base,
  root: fileURLToPath(new URL('../../frontend/web/', import.meta.url)),
  server: {
    ...base.server,
    port: Number(process.env.DEMO_WEB_PORT),
    strictPort: true,
    proxy: Object.fromEntries(
      Object.entries(base.server.proxy).map(([path, rule]) => [path, { ...rule, target }])
    ),
  },
};
