// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/**
 * @title TrustLogAnchor
 * @notice Minimal on-chain integrity anchor for TrustLog Chain (V2).
 * @dev Records sequential block IDs (starting at 1) mapped to immutable non-zero
 *      32-byte block hashes. Only the authorized writer account may anchor blocks.
 */
contract TrustLogAnchor {
    string public constant CONTRACT_VERSION = "2.0.0";

    address public immutable authorizedWriter;
    uint256 public lastAnchoredId;
    mapping(uint256 => bytes32) public blockHashById;

    event BlockAnchored(
        uint256 indexed blockId,
        bytes32 indexed blockHash,
        address indexed writer
    );

    error UnauthorizedAccount(address caller);
    error InvalidBlockHash();
    error BlockAlreadyAnchored(uint256 blockId);
    error NonSequentialBlockId(uint256 expected, uint256 provided);

    constructor() {
        authorizedWriter = msg.sender;
    }

    /**
     * @notice Anchor the 32-byte hash of the next sequential block.
     * @param blockId Must equal lastAnchoredId + 1 (starts at 1).
     * @param blockHash Must be a non-zero 32-byte digest.
     */
    function anchorBlock(uint256 blockId, bytes32 blockHash) external {
        if (msg.sender != authorizedWriter) {
            revert UnauthorizedAccount(msg.sender);
        }
        if (blockHash == bytes32(0)) {
            revert InvalidBlockHash();
        }
        if (blockId >= 1 && blockHashById[blockId] != bytes32(0)) {
            revert BlockAlreadyAnchored(blockId);
        }
        uint256 expectedId = lastAnchoredId + 1;
        if (blockId != expectedId) {
            revert NonSequentialBlockId(expectedId, blockId);
        }

        blockHashById[blockId] = blockHash;
        lastAnchoredId = blockId;

        emit BlockAnchored(blockId, blockHash, msg.sender);
    }

    /**
     * @notice Read the confirmed hash for a block ID (bytes32(0) if not anchored).
     */
    function readHash(uint256 blockId) external view returns (bytes32) {
        return blockHashById[blockId];
    }
}
