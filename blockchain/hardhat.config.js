const fs = require("node:fs");
const { subtask } = require("hardhat/config");
const {
  TASK_COMPILE_SOLIDITY_GET_SOLC_BUILD,
} = require("hardhat/builtin-tasks/task-names");
require("@nomicfoundation/hardhat-ethers");

subtask(TASK_COMPILE_SOLIDITY_GET_SOLC_BUILD, async (args, _hre, runSuper) => {
  if (args.solcVersion === "0.8.24") {
    const compilerPath = require.resolve("solc/soljson.js");
    return {
      compilerPath,
      isSolcJs: true,
      version: "0.8.24",
      longVersion: "0.8.24+commit.e11b9ed9",
    };
  }
  return runSuper();
});

function readPrivateKeyFromEnv() {
  const direct = (process.env.SEPOLIA_PRIVATE_KEY || "").trim();
  if (direct) {
    return direct.startsWith("0x") ? direct : `0x${direct}`;
  }
  const keyFile = (process.env.SEPOLIA_PRIVATE_KEY_FILE || "").trim();
  if (keyFile && fs.existsSync(keyFile)) {
    const content = fs.readFileSync(keyFile, "utf8").trim();
    if (content) {
      return content.startsWith("0x") ? content : `0x${content}`;
    }
  }
  return null;
}

function readRpcUrlFromEnv() {
  const direct = (process.env.SEPOLIA_RPC_URL || "").trim();
  if (direct) {
    return direct;
  }
  const rpcFile = (process.env.SEPOLIA_RPC_URL_FILE || "").trim();
  if (rpcFile && fs.existsSync(rpcFile)) {
    const content = fs.readFileSync(rpcFile, "utf8").trim();
    if (content) {
      return content;
    }
  }
  return "";
}

const sepoliaRpcUrl = readRpcUrlFromEnv();
const sepoliaPrivateKey = readPrivateKeyFromEnv();

const networks = {
  hardhat: {
    chainId: 31337,
  },
  localhost: {
    url: (process.env.LOCAL_RPC_URL || "http://127.0.0.1:8545").trim(),
  },
};

if (sepoliaRpcUrl) {
  networks.sepolia = {
    url: sepoliaRpcUrl,
    chainId: 11155111,
    accounts: sepoliaPrivateKey ? [sepoliaPrivateKey] : [],
  };
}

/** @type import('hardhat/config').HardhatUserConfig */
module.exports = {
  solidity: {
    version: "0.8.24",
    settings: {
      optimizer: {
        enabled: true,
        runs: 200,
      },
      evmVersion: "shanghai",
    },
  },
  paths: {
    sources: "./contracts",
    tests: "./tests",
    cache: "./cache",
    artifacts: "./artifacts",
  },
  networks,
};
