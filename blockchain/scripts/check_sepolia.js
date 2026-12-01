const hre = require("hardhat");

const SEPOLIA_CHAIN_ID = 11155111n;

async function main() {
  const { ethers, network } = hre;
  const provider = ethers.provider;
  const net = await provider.getNetwork();

  if (network.name === "sepolia" && net.chainId !== SEPOLIA_CHAIN_ID) {
    throw new Error(
      `Expected Sepolia chain ID ${SEPOLIA_CHAIN_ID}, got ${net.chainId}`
    );
  }

  const report = {
    network: network.name,
    chain_id: Number(net.chainId),
    latest_block: await provider.getBlockNumber(),
  };

  const signers = await ethers.getSigners();
  if (signers.length > 0) {
    const wallet = signers[0];
    const balance = await provider.getBalance(wallet.address);
    report.wallet_address = wallet.address;
    report.wallet_balance_eth = ethers.formatEther(balance);
  }

  const contractAddress = (process.env.TRUSTLOG_CONTRACT_ADDRESS || "").trim();
  if (contractAddress) {
    const code = await provider.getCode(contractAddress);
    if (!code || code === "0x") {
      throw new Error(`No bytecode deployed at ${contractAddress}`);
    }
    const contract = await ethers.getContractAt("TrustLogAnchor", contractAddress);
    report.contract_address = contractAddress;
    report.bytecode_length = (code.length - 2) / 2;
    report.contract_version = await contract.CONTRACT_VERSION();
    report.authorized_writer = await contract.authorizedWriter();
    report.last_anchored_id = Number(await contract.lastAnchoredId());
  }

  console.log(JSON.stringify(report, null, 2));
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
