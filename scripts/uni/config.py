"""Addresses, event topics and rules. Contract addresses come from the official Uniswap deployment pages
(developers.uniswap.org, read 2026-12-27) and are re-checked on chain by scripts/check_contracts.py."""
from .keccak import selector, topic

CHAIN_ID = 43114
EXPLORER = "https://snowscan.xyz"
V2_BACKFILL_MIN_USD = 100    # first backfill only: a v2 pair is in scope when it holds this much of a trusted token
PUBLIC_RPC = "https://api.avax.network/ext/bc/C/rpc"   # the node the Live tab reads in the browser; never taken from the environment

V2_FACTORY = "0x9e5a52f57b3038f1b8eee45f28b3c1967e22799c"
V2_ROUTER02 = "0x4752ba5dbc23f44d87826276bf6fd6b1c372ad24"
V3_FACTORY = "0x740b1c1de25031c31ff4fc9a62f554a55cdc1bad"
V3_NFPM = "0x655c406ebfa14ee2006250925e54ec43ad184f8b"
V3_SWAPROUTER02 = "0xbb00ff08d01d300023c629e8ffffcb65a5a578ce"
V3_TICKLENS = "0xeb9ffc8bf81b4ffd11fb6a63a6b0f098c6e21950"
V3_QUOTERV2 = "0xbe0f5544ec67e9b3b2d979aaa43f18fd87e6257f"
V4_POOLMANAGER = "0x06380c0e0912312b5150364b9dc4542ba0dbbc85"
V4_POSM = "0xb74b1f14d2754acfcbbe1a221023a5cf50ab8acd"
V4_STATEVIEW = "0xc3c9e198c735a4b97e3e683f391ccbdd60b69286"
V4_RESERVESLENS = "0x0000001b173c3bbf3984d417d8614e3eed34865b"
UNIVERSAL_ROUTERS = {
    "0x94b75331ae8d42c1b61065089b7d48fe14aa73b7": "Universal Router",
    "0x8b844f885672f333bc0042cb669255f93a4c1e6b": "Universal Router 2.1.1",
    "0x661e93cca42afacb172121ef892830ca3b70f08d": "Universal Router 2.1.2",
}
# Labels taken only from the official Uniswap deployment pages.
UNISWAP_ROUTERS = dict(UNIVERSAL_ROUTERS)
UNISWAP_ROUTERS[V3_SWAPROUTER02] = "SwapRouter02"
UNISWAP_ROUTERS[V2_ROUTER02] = "V2 Router02"
UNISWAP_ROUTERS[V3_NFPM] = "v3 Position Manager"
UNISWAP_ROUTERS[V4_POSM] = "v4 Position Manager"

NATIVE = "0x0000000000000000000000000000000000000000"
WAVAX = "0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7"

# Trusted tokens, by address only. kind: stable (valued at 1 USD, peg checked every run against DefiLlama
# coins), avax, lst (AVAX liquid staking), btc, eth, fx. Symbols here are our own labels, not token output.
TRUSTED = {
    "0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e": ("USDC", "stable"),
    "0x9702230a8ea53601f5cd2dc00fdbc13d4df4a8c7": ("USDt", "stable"),
    "0xa7d7079b0fead91f3e65f86e8915cb59c1a4c664": ("USDC.e", "stable"),
    "0xc7198437980c041c805a1edcba50c1ce5db95118": ("USDT.e", "stable"),
    "0xd586e7f844cea2f87f50152665bcbc2c279d8d70": ("DAI.e", "stable"),
    "0x00000000efe302beaa2b3e6e1b18d08d69a9012a": ("AUSD", "stable"),
    "0x9a5926fd88f747c357738b1e82afb46ab80f0a6b": ("USAT", "stable"),
    WAVAX: ("WAVAX", "avax"),
    NATIVE: ("AVAX", "avax"),
    "0x2b2c81e08f1af8835a78bb2a90ae924ace0ea4be": ("sAVAX", "lst"),
    "0xa25eaf2906fa1a3a13edac9b9657108af7b703e3": ("stAVAX", "lst"),
    "0x152b9d0fdc40c096757f570a51e494bd4b943e50": ("BTC.b", "btc"),
    "0x50b7545627a5162f82a992c33b87adc75187b218": ("WBTC.e", "btc"),
    "0x49d5c2bdffac6ce2bfdb6640f4f80f226bc10bab": ("WETH.e", "eth"),
    "0xc891eb4cbdeff6e073e859e987815ed1505c2acd": ("EURC", "fx"),
}
STABLES = {a for a, (_, k) in TRUSTED.items() if k == "stable"}
# A wrapped or staked token and the asset it tracks. In an hour without a trade the token keeps its last
# ratio to that asset (a frozen USD price would drift from the market within days).
PEG_ANCHOR = {
    "0x2b2c81e08f1af8835a78bb2a90ae924ace0ea4be": WAVAX,                                          # sAVAX
    "0xa25eaf2906fa1a3a13edac9b9657108af7b703e3": WAVAX,                                          # stAVAX
    "0x50b7545627a5162f82a992c33b87adc75187b218": "0x152b9d0fdc40c096757f570a51e494bd4b943e50",  # WBTC.e -> BTC.b
}
STABLE_PEG_TOL = 0.02          # a stable more than 2% off 1 USD at DefiLlama fails the build
MIN_PRICE_LIQ_USD = 10000      # a non-trusted token is priced only from a pool holding this much trusted value
DERIVED_CONFIRM_TOL = 0.05     # a derived price counts in full when DefiLlama's price is within 5% of it
MIN_HOUR_VOL_USD = 200        # an hourly price point needs this much trusted volume, else carry forward
WHALE_USD = 50000
OVERLAP_BLOCKS = 600           # every incremental run rescans this many blocks before its checkpoint
SAFE_LAG_BLOCKS = 120          # stay this far behind the head (about 2.3 minutes)
MIN_LAG_BLOCKS = 40            # when syncing to a fixed block, wait until the head is this far past it
TRADE_START = "2026-09-01"     # first UTC day of trade-level v3 and v2 data

TOPIC = {k: topic(s) for k, s in {
    "v3_created": "PoolCreated(address,address,uint24,int24,address)",
    "v3_init": "Initialize(uint160,int24)",
    "v3_swap": "Swap(address,address,int256,int256,uint160,uint128,int24)",
    "v3_mint": "Mint(address,address,int24,int24,uint128,uint256,uint256)",
    "v3_burn": "Burn(address,int24,int24,uint128,uint256,uint256)",
    "v3_collect": "Collect(address,address,int24,int24,uint128,uint128)",
    "v3_flash": "Flash(address,address,uint256,uint256,uint256,uint256)",
    "v3_collect_protocol": "CollectProtocol(address,address,uint128,uint128)",
    "v3_set_fee_protocol": "SetFeeProtocol(uint8,uint8,uint8,uint8)",
    "nfpm_inc": "IncreaseLiquidity(uint256,uint128,uint256,uint256)",
    "nfpm_dec": "DecreaseLiquidity(uint256,uint128,uint256,uint256)",
    "nfpm_collect": "Collect(uint256,address,uint256,uint256)",
    "erc721_transfer": "Transfer(address,address,uint256)",
    "v2_created": "PairCreated(address,address,address,uint256)",
    "v2_swap": "Swap(address,uint256,uint256,uint256,uint256,address)",
    "v2_mint": "Mint(address,uint256,uint256)",
    "v2_burn": "Burn(address,uint256,uint256,address)",
    "v2_sync": "Sync(uint112,uint112)",
    "v4_init": "Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)",
    "v4_modify": "ModifyLiquidity(bytes32,address,int24,int24,int256,bytes32)",
    "v4_swap": "Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)",
    "v4_donate": "Donate(bytes32,address,uint256,uint256)",
    "v4_protocol_fee": "ProtocolFeeUpdated(bytes32,uint24)",
}.items()}
TOPIC_NAME = {v: k for k, v in TOPIC.items()}

SEL = {k: selector(s) for k, s in {
    "symbol": "symbol()", "decimals": "decimals()", "balanceOf": "balanceOf(address)", "slot0": "slot0()",
    "liquidity": "liquidity()", "factory": "factory()", "owner": "owner()", "feeTo": "feeTo()",
    "getReserves": "getReserves()", "ownerOf": "ownerOf(uint256)", "token0": "token0()", "token1": "token1()",
    "fee": "fee()", "tickSpacing": "tickSpacing()", "protocolFees": "protocolFees()",
    "getPool": "getPool(address,address,uint24)", "getPair": "getPair(address,address)",
    "allPairsLength": "allPairsLength()", "protocolFeeController": "protocolFeeController()",
    "v4_getSlot0": "getSlot0(bytes32)", "v4_getLiquidity": "getLiquidity(bytes32)",
    "getPopulatedTicksInWord": "getPopulatedTicksInWord(address,int16)", "ticks": "ticks(int24)",
    "v4_getTickLiquidity": "getTickLiquidity(bytes32,int24)", "v4_getTickBitmap": "getTickBitmap(bytes32,int16)",
    "tickBitmap": "tickBitmap(int16)", "positions": "positions(uint256)", "nextTokenId": "nextTokenId()",
    "v4_getPositionLiquidity": "getPositionLiquidity(bytes32,bytes32)",
}.items()}

V4_DYNAMIC_FEE_FLAG = 0x800000
