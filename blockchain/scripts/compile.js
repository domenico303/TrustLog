const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const rootDir = path.resolve(__dirname, "..");
const npxCmd = process.platform === "win32" ? "npx.cmd" : "npx";

execFileSync(npxCmd, ["hardhat", "compile"], {
  cwd: rootDir,
  stdio: "inherit",
  env: {
    ...process.env,
    CI: "true",
    HARDHAT_DISABLE_TELEMETRY_PROMPT: "true",
  },
});

const artifactPath = path.join(
  rootDir,
  "artifacts",
  "contracts",
  "TrustLogAnchor.sol",
  "TrustLogAnchor.json"
);
const artifact = JSON.parse(fs.readFileSync(artifactPath, "utf8"));

const abiOutPath = path.join(rootDir, "contracts", "TrustLogAnchor.abi.json");
fs.writeFileSync(abiOutPath, JSON.stringify(artifact.abi, null, 2) + "\n", "utf8");

console.log(`Exported ABI to ${path.relative(rootDir, abiOutPath)}`);
