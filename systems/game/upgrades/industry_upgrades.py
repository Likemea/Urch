# systems/game/upgrades/industry_upgrades.py

REFINERY_SLOT_TIERS = {
    0: 0,
    1: 1,
    2: 1,
    3: 2,
    4: 2,
    5: 3,
    6: 3,
    7: 4,
}

AUTOROLL_TANK_HOURS = {
    0: 2,
    1: 4,
    2: 6,
    3: 8,
    4: 12,
    5: 16,
    6: 24,
}


def get_refinery_slots(tier: int) -> int:
    if tier <= 0:
        return 0
    return REFINERY_SLOT_TIERS.get(min(7, int(tier)), 4)


def get_autoroll_tank_seconds(tier: int) -> int:
    hours = AUTOROLL_TANK_HOURS.get(min(6, max(0, int(tier))), 24)
    return hours * 3600


INDUSTRY_UPGRADES = {
    "refinery_tier": {
        "name": "🏭 Compound Refinery",
        "description": "Unlocks /refinery and Crude Oil drops on manual rolls.\nHigher tiers unlock recipe tiers and extra parallel slots (up to 4).",
        "max_tier": 7,
        "requirements": {
            1: {"steel": 4, "coal": 3, "charge": 2},
            2: {"cast_iron": 6, "coke": 4, "planetary": 3},
            3: {"lead_glass": 6, "solder": 6, "infuntus": 2},
            4: {"carbide": 8, "heavy_water": 6, "matter": 4},
            5: {"osmiridium": 8, "cryo_cell": 6, "perfect": 3},
            6: {"lithium_battery": 10, "lutetium_alloy": 8, "vector": 2},
            7: {"radium_cell": 10, "starium_plate": 10, "aquatic": 2},
        },
        "effect": lambda tier, user: {
            "refinery_tier": tier,
            "refinery_slots": get_refinery_slots(tier),
        },
    },
    "forge_tier": {
        "name": "🔥 Thermal Forge",
        "description": "Unlocks /forge to upgrade Refinery Fuel.\nEach tier unlocks the next Fuel tier and gives +50% speed to lower fuels.",
        "max_tier": 6,
        "requirements": {
            1: {"cast_iron": 4, "coke": 4},
            2: {"lead_glass": 4, "solder": 4, "cast_iron": 8},
            3: {"carbide": 6, "heavy_water": 4, "solder": 6},
            4: {"osmiridium": 6, "cryo_cell": 6, "carbide": 8},
            5: {"lithium_battery": 8, "lutetium_alloy": 8, "osmiridium": 8},
            6: {"radium_cell": 10, "starium_plate": 10, "lutetium_alloy": 8},
        },
        "effect": lambda tier, user: {"forge_tier": tier},
    },
    "fuel_extractor": {
        "name": "🛢️ Crude Extractor",
        "description": "Increases manual roll Crude Oil drop chance (+5% per tier, base 15%).\nTier 5 and Tier 10 add +1 Crude Oil per drop.",
        "max_tier": 10,
        "requirements": {
            1: {"cast_iron": 2, "coal": 4},
            2: {"cast_iron": 4, "coke": 4},
            3: {"lead_glass": 4, "coke": 6},
            4: {"solder": 6, "lead_glass": 4},
            5: {"carbide": 6, "heavy_water": 4, "clovers": 2500},
            6: {"osmiridium": 6, "carbide": 6},
            7: {"cryo_cell": 8, "osmiridium": 6},
            8: {"lithium_battery": 8, "lutetium_alloy": 6},
            9: {"radium_cell": 10, "starium_plate": 8, "clovers": 25000},
            10: {"comettium_rod": 8, "neutron_plate": 6, "clovers": 100000},
        },
        "effect": lambda tier, user: {
            "fuel_drop_chance": 0.15 + (0.05 * tier),
            "fuel_drop_yield": 1 + (1 if tier >= 5 else 0) + (1 if tier >= 10 else 0),
        },
    },
    "clover_harvester": {
        "name": "☘ Clover Press",
        "description": "Increases manual roll Clover yield by +0.5x per tier (up to 5.0x).",
        "max_tier": 8,
        "requirements": {
            1: {"cast_iron": 3, "clovers": 250},
            2: {"coke": 5, "cast_iron": 4, "clovers": 750},
            3: {"lead_glass": 5, "solder": 4, "clovers": 2000},
            4: {"carbide": 6, "heavy_water": 4, "clovers": 5000},
            5: {"osmiridium": 6, "cryo_cell": 6, "clovers": 15000},
            6: {"lithium_battery": 8, "lutetium_alloy": 6, "clovers": 40000},
            7: {"radium_cell": 8, "starium_plate": 8, "clovers": 100000},
            8: {"comettium_rod": 6, "neutron_plate": 6, "clovers": 250000},
        },
        "effect": lambda tier, user: {"manual_clover_mult": 1.0 + (0.5 * tier)},
    },
    "autoroll_tank": {
        "name": "⛽ Autoroll Tank",
        "description": "Expands Autoroll Fuel Tank capacity from 2h up to 24h.",
        "max_tier": 6,
        "requirements": {
            1: {"cast_iron": 4, "coke": 2},
            2: {"lead_glass": 4, "solder": 4},
            3: {"carbide": 6, "heavy_water": 6},
            4: {"osmiridium": 8, "cryo_cell": 6},
            5: {"lithium_battery": 8, "lutetium_alloy": 8},
            6: {"radium_cell": 10, "starium_plate": 10},
        },
        "effect": lambda tier, user: {"autoroll_tank_seconds": get_autoroll_tank_seconds(tier)},
    },
    "industrial_luck": {
        "name": "⚙️ Industrial Luck",
        "description": "Multiplies total Luck by 2x compounding per tier.",
        "max_tier": 14,
        "requirements": {
            1: {"cast_iron": 3, "coke": 3},
            2: {"cast_iron": 8, "coke": 8},
            3: {"lead_glass": 5, "solder": 5},
            4: {"lead_glass": 12, "solder": 12},
            5: {"carbide": 6, "heavy_water": 6},
            6: {"carbide": 14, "heavy_water": 14},
            7: {"osmiridium": 6, "cryo_cell": 6},
            8: {"osmiridium": 16, "cryo_cell": 16},
            9: {"lithium_battery": 8, "lutetium_alloy": 8},
            10: {"lithium_battery": 18, "lutetium_alloy": 18, "clovers": 50000},
            11: {"radium_cell": 10, "starium_plate": 10, "clovers": 150000},
            12: {"radium_cell": 20, "starium_plate": 20, "clovers": 400000},
            13: {"comettium_rod": 10, "neutron_plate": 10, "clovers": 1000000},
            14: {"comettium_rod": 25, "neutron_plate": 25, "clovers": 2500000},
        },
        "effect": lambda tier, user: {"exp_bonus": 2.0**tier},
    },
    "pit_smelter": {
        "name": "🌋 Pit Catalyst",
        "description": "Boosts permanent Pit Luck gained from sacrifices (+25% per tier, up to 2.75x).",
        "max_tier": 7,
        "requirements": {
            1: {"cast_iron": 4, "coke": 4},
            2: {"lead_glass": 6, "solder": 6},
            3: {"carbide": 8, "heavy_water": 6},
            4: {"osmiridium": 8, "cryo_cell": 8},
            5: {"lithium_battery": 10, "lutetium_alloy": 10},
            6: {"radium_cell": 12, "starium_plate": 12, "clovers": 100000},
            7: {"comettium_rod": 12, "neutron_plate": 12, "clovers": 500000},
        },
        "effect": lambda tier, user: {"pit_yield_mult": 1.0 + (0.25 * tier)},
    },
}
