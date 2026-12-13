import { execFileSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(webRoot, "../..");
const credentialsPath = resolve(webRoot, ".e2e/firm.json");

export default function globalSetup(): void {
  execFileSync("uv", ["run", "python", "-m", "tests.e2e.seed", "setup", credentialsPath], {
    cwd: repoRoot,
    stdio: "inherit",
  });
}
