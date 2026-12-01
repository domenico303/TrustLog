const { expect } = require("chai");
const { ethers } = require("hardhat");

async function expectCustomError(txPromise, contractInterface, expectedName) {
  let reverted = false;
  try {
    const tx = await txPromise;
    await tx.wait();
  } catch (err) {
    reverted = true;
    const rawData =
      err?.data ??
      err?.error?.data?.data ??
      err?.error?.data ??
      err?.info?.error?.data ??
      null;

    if (typeof rawData === "string" && rawData.startsWith("0x") && rawData.length >= 10) {
      const parsed = contractInterface.parseError(rawData);
      expect(parsed, `Could not parse revert data ${rawData}`).to.not.equal(null);
      expect(parsed.name).to.equal(expectedName);
    } else {
      expect(String(err.message || err)).to.include(expectedName);
    }
  }
  expect(reverted, `Expected transaction to revert with ${expectedName}`).to.equal(true);
}

describe("TrustLogAnchor", function () {
  const HASH_1 = "0x" + "11".repeat(32);
  const HASH_2 = "0x" + "22".repeat(32);
  const ZERO_HASH = "0x" + "00".repeat(32);

  async function deployFixture() {
    const [owner, unauthorized, reader] = await ethers.getSigners();
    const factory = await ethers.getContractFactory("TrustLogAnchor", owner);
    const contract = await factory.deploy();
    await contract.waitForDeployment();
    return { contract, owner, unauthorized, reader };
  }

  it("initializes with counter 0, version 2.0.0 and deployer as authorized writer", async function () {
    const { contract, owner } = await deployFixture();

    expect(await contract.CONTRACT_VERSION()).to.equal("2.0.0");
    expect(await contract.authorizedWriter()).to.equal(owner.address);
    expect(await contract.lastAnchoredId()).to.equal(0n);
    expect(await contract.readHash(1)).to.equal(ZERO_HASH);
    expect(await contract.blockHashById(1)).to.equal(ZERO_HASH);
  });

  it("anchors sequential block IDs starting from 1 and emits BlockAnchored", async function () {
    const { contract, owner, reader } = await deployFixture();

    const tx1 = await contract.anchorBlock(1, HASH_1);
    const receipt1 = await tx1.wait();

    expect(await contract.lastAnchoredId()).to.equal(1n);
    expect(await contract.readHash(1)).to.equal(HASH_1);
    expect(await contract.blockHashById(1)).to.equal(HASH_1);

    const parsedLogs = receipt1.logs
      .map((log) => {
        try {
          return contract.interface.parseLog(log);
        } catch {
          return null;
        }
      })
      .filter(Boolean);
    expect(parsedLogs).to.have.lengthOf(1);
    expect(parsedLogs[0].name).to.equal("BlockAnchored");
    expect(parsedLogs[0].args.blockId).to.equal(1n);
    expect(parsedLogs[0].args.blockHash).to.equal(HASH_1);
    expect(parsedLogs[0].args.writer).to.equal(owner.address);

    await (await contract.anchorBlock(2, HASH_2)).wait();
    expect(await contract.lastAnchoredId()).to.equal(2n);
    expect(await contract.readHash(2)).to.equal(HASH_2);

    // Any external account can read confirmed hashes without write permissions
    const readOnlyContract = contract.connect(reader);
    expect(await readOnlyContract.lastAnchoredId()).to.equal(2n);
    expect(await readOnlyContract.readHash(1)).to.equal(HASH_1);
    expect(await readOnlyContract.readHash(2)).to.equal(HASH_2);
  });

  it("rejects duplicate block ID and preserves original immutable hash", async function () {
    const { contract } = await deployFixture();

    await (await contract.anchorBlock(1, HASH_1)).wait();

    await expectCustomError(
      contract.anchorBlock(1, HASH_1),
      contract.interface,
      "BlockAlreadyAnchored"
    );
    await expectCustomError(
      contract.anchorBlock(1, HASH_2),
      contract.interface,
      "BlockAlreadyAnchored"
    );

    expect(await contract.lastAnchoredId()).to.equal(1n);
    expect(await contract.readHash(1)).to.equal(HASH_1);
  });

  it("rejects anchoring from an unauthorized account", async function () {
    const { contract, unauthorized } = await deployFixture();
    const attackerContract = contract.connect(unauthorized);

    await expectCustomError(
      attackerContract.anchorBlock(1, HASH_1),
      contract.interface,
      "UnauthorizedAccount"
    );

    expect(await contract.lastAnchoredId()).to.equal(0n);
    expect(await contract.readHash(1)).to.equal(ZERO_HASH);
  });

  it("rejects non-sequential IDs (0 or skipped IDs) and zero hash", async function () {
    const { contract } = await deployFixture();

    await expectCustomError(
      contract.anchorBlock(0, HASH_1),
      contract.interface,
      "NonSequentialBlockId"
    );
    await expectCustomError(
      contract.anchorBlock(2, HASH_1),
      contract.interface,
      "NonSequentialBlockId"
    );
    await expectCustomError(
      contract.anchorBlock(1, ZERO_HASH),
      contract.interface,
      "InvalidBlockHash"
    );

    expect(await contract.lastAnchoredId()).to.equal(0n);
  });
});
