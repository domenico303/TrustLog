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

  const signers = await ethers.getSigners();
  if (signers.length === 0) {
    throw new Error(
      "No deployer account configured. Provide SEPOLIA_PRIVATE_KEY or SEPOLIA_PRIVATE_KEY_FILE at runtime."
    );
  }

  const deployer = signers[0];
  const balance = await provider.getBalance(deployer.address);
  if (balance === 0n) {
    throw new Error(
      `Deployer account ${deployer.address} has zero ETH balance on chain ${net.chainId}`
    );
  }

  const factory = await ethers.getContractFactory("TrustLogAnchor", deployer);
  const contract = await factory.deploy();
  const deployTx = contract.deploymentTransaction();
  await contract.waitForDeployment();

  const address = await contract.getAddress();
  const receipt = deployTx ? await provider.getTransactionReceipt(deployTx.hash) : null;

  const bytecode = await provider.getCode(address);
  if (!bytecode || bytecode === "0x") {
    throw new Error(`No bytecode found at deployed address ${address}`);
  }

  const version = await contract.CONTRACT_VERSION();
  const writer = await contract.authorizedWriter();
  const lastAnchoredId = await contract.lastAnchoredId();

  const summary = {
    network: network.name,
    chain_id: Number(net.chainId),
    contract_version: version,
    contract_address: address,
    authorized_writer: writer,
    last_anchored_id: Number(lastAnchoredId),
    deploy_tx_hash: deployTx ? deployTx.hash : null,
    deploy_block_number: receipt ? receipt.blockNumber : null,
    deployer_balance_wei: balance.toString(),
  };

  console.log(JSON.stringify(summary, null, 2));
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
