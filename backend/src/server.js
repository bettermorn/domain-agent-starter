import dotenv from "dotenv";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createApp } from "./app.js";

const here = path.dirname(fileURLToPath(import.meta.url));
dotenv.config({ path: path.resolve(here, "../../config.env") });

const port = Number(process.env.BACKEND_PORT || 3001);
const app = createApp();
const server = app.listen(port, "127.0.0.1", () => console.log(`DAO backend listening on http://127.0.0.1:${port}`));

async function close() {
  server.close(async () => {
    if (app.locals.pool) await app.locals.pool.end().catch(() => {});
    process.exit(0);
  });
}
process.on("SIGTERM", close);
process.on("SIGINT", close);
