# systems/game/refineryrecipes.py
"""Industrial item definitions, Compound Refinery recipes, Thermal Forge fuel upgrades, and Clover Fuel specs."""

from typing import Any

REFINERY_FUEL_TIERS: dict[int, dict[str, Any]] = {
    1: {"id": "ref_fuel_t1", "name": "🛢️ Crude Oil", "short": "Crude Oil"},
    2: {"id": "ref_fuel_t2", "name": "⛽ Diesel", "short": "Diesel"},
    3: {"id": "ref_fuel_t3", "name": "🔥 Kerosene", "short": "Kerosene"},
    4: {"id": "ref_fuel_t4", "name": "🧪 Hydrazine", "short": "Hydrazine"},
    5: {"id": "ref_fuel_t5", "name": "❄️ Liquid Hydrogen", "short": "Liquid Hydrogen"},
    6: {"id": "ref_fuel_t6", "name": "⚛️ Deuterium", "short": "Deuterium"},
    7: {"id": "ref_fuel_t7", "name": "🔶 Antimatter Fuel", "short": "Antimatter Fuel"},
}

REFINERY_FUEL_ID_TO_TIER: dict[str, int] = {
    info["id"]: tier for tier, info in REFINERY_FUEL_TIERS.items()
}

CLOVER_FUEL_SPECS: dict[str, dict[str, Any]] = {
    "cfuel_mk1": {
        "name": "🍀🛢️ Clover Fuel Mk. I",
        "short": "Clover Fuel Mk. I",
        "tier": 1,
        "duration_seconds": 600,
        "luck_mult": 1.0,
        "extra_rolls": 0,
        "depleted_id": "cfuel_mk1_depleted",
    },
    "cfuel_mk2": {
        "name": "🍀🛢️ Clover Fuel Mk. II",
        "short": "Clover Fuel Mk. II",
        "tier": 2,
        "duration_seconds": 1800,
        "luck_mult": 1.25,
        "extra_rolls": 1,
        "depleted_id": "cfuel_mk2_depleted",
    },
    "cfuel_mk3": {
        "name": "🍀🛢️ Clover Fuel Mk. III",
        "short": "Clover Fuel Mk. III",
        "tier": 3,
        "duration_seconds": 3600,
        "luck_mult": 1.6,
        "extra_rolls": 2,
        "depleted_id": "cfuel_mk3_depleted",
    },
    "cfuel_mk4": {
        "name": "🍀🛢️ Clover Fuel Mk. IV",
        "short": "Clover Fuel Mk. IV",
        "tier": 4,
        "duration_seconds": 5400,
        "luck_mult": 2.25,
        "extra_rolls": 3,
        "depleted_id": "cfuel_mk4_depleted",
    },
    "cfuel_mk5": {
        "name": "🍀🛢️ Clover Fuel Mk. V",
        "short": "Clover Fuel Mk. V",
        "tier": 5,
        "duration_seconds": 7200,
        "luck_mult": 3.5,
        "extra_rolls": 5,
        "depleted_id": "cfuel_mk5_depleted",
    },
    "cfuel_mk6": {
        "name": "🍀🛢️ Clover Fuel Mk. VI",
        "short": "Clover Fuel Mk. VI",
        "tier": 6,
        "duration_seconds": 10800,
        "luck_mult": 6.0,
        "extra_rolls": 8,
        "depleted_id": "cfuel_mk6_depleted",
    },
}

ITEM_DATA: dict[str, dict[str, str]] = {
    # Refinery fuels
    "ref_fuel_t1": {
        "name": "🛢️ Crude Oil",
        "description": "Tier 1 refinery fuel. Drops from manual rolls.",
        "category": "refinery_fuel",
    },
    "ref_fuel_t2": {
        "name": "⛽ Diesel",
        "description": "Tier 2 refinery fuel.",
        "category": "refinery_fuel",
    },
    "ref_fuel_t3": {
        "name": "🔥 Kerosene",
        "description": "Tier 3 refinery fuel.",
        "category": "refinery_fuel",
    },
    "ref_fuel_t4": {
        "name": "🧪 Hydrazine",
        "description": "Tier 4 refinery fuel.",
        "category": "refinery_fuel",
    },
    "ref_fuel_t5": {
        "name": "❄️ Liquid Hydrogen",
        "description": "Tier 5 refinery fuel.",
        "category": "refinery_fuel",
    },
    "ref_fuel_t6": {
        "name": "⚛️ Deuterium",
        "description": "Tier 6 refinery fuel.",
        "category": "refinery_fuel",
    },
    "ref_fuel_t7": {
        "name": "🔶 Antimatter Fuel",
        "description": "Tier 7 refinery fuel.",
        "category": "refinery_fuel",
    },
    # Autoroll clover fuels & depleted outputs
    "cfuel_mk1": {
        "name": "🍀🛢️ Clover Fuel Mk. I",
        "description": "10m autoroll burn per unit.",
        "category": "autoroll_fuel",
    },
    "cfuel_mk1_depleted": {
        "name": "⚫ Depleted Clover Fuel Mk. I",
        "description": "Recyclable into Clover Fuel Mk. II.",
        "category": "depleted_fuel",
    },
    "cfuel_mk2": {
        "name": "🍀🛢️ Clover Fuel Mk. II",
        "description": "30m autoroll burn, 1.25x luck, +1 roll.",
        "category": "autoroll_fuel",
    },
    "cfuel_mk2_depleted": {
        "name": "⚫ Depleted Clover Fuel Mk. II",
        "description": "Recyclable into Clover Fuel Mk. III.",
        "category": "depleted_fuel",
    },
    "cfuel_mk3": {
        "name": "🍀🛢️ Clover Fuel Mk. III",
        "description": "60m autoroll burn, 1.6x luck, +2 rolls.",
        "category": "autoroll_fuel",
    },
    "cfuel_mk3_depleted": {
        "name": "⚫ Depleted Clover Fuel Mk. III",
        "description": "Recyclable into Clover Fuel Mk. IV.",
        "category": "depleted_fuel",
    },
    "cfuel_mk4": {
        "name": "🍀🛢️ Clover Fuel Mk. IV",
        "description": "90m autoroll burn, 2.25x luck, +3 rolls.",
        "category": "autoroll_fuel",
    },
    "cfuel_mk4_depleted": {
        "name": "⚫ Depleted Clover Fuel Mk. IV",
        "description": "Recyclable into Clover Fuel Mk. V.",
        "category": "depleted_fuel",
    },
    "cfuel_mk5": {
        "name": "🍀🛢️ Clover Fuel Mk. V",
        "description": "2h autoroll burn, 3.5x luck, +5 rolls.",
        "category": "autoroll_fuel",
    },
    "cfuel_mk5_depleted": {
        "name": "⚫ Depleted Clover Fuel Mk. V",
        "description": "Recyclable into Clover Fuel Mk. VI.",
        "category": "depleted_fuel",
    },
    "cfuel_mk6": {
        "name": "🍀🛢️ Clover Fuel Mk. VI",
        "description": "3h autoroll burn, 6x luck, +8 rolls.",
        "category": "autoroll_fuel",
    },
    "cfuel_mk6_depleted": {
        "name": "⚫ Depleted Clover Fuel Mk. VI",
        "description": "Re-enrichable into Clover Fuel Mk. VI at Refinery T7.",
        "category": "depleted_fuel",
    },
    # Compounds (T1 - T7)
    "cast_iron": {
        "name": "🔩 Cast Iron",
        "description": "High-carbon smelted steel.",
        "category": "compound",
    },
    "coke": {
        "name": "🪨 Coal Coke",
        "description": "Baked coal for high-heat smelting.",
        "category": "compound",
    },
    "lead_glass": {
        "name": "🪟 Leaded Glass",
        "description": "Radiation-shielded glass.",
        "category": "compound",
    },
    "solder": {
        "name": "🔌 Industrial Solder",
        "description": "Low-melt alloy for heavy wiring.",
        "category": "compound",
    },
    "carbide": {
        "name": "⚙️ Tungsten Carbide",
        "description": "Hard tooling alloy.",
        "category": "compound",
    },
    "heavy_water": {
        "name": "💧 Heavy Water",
        "description": "Dense coolant and moderator.",
        "category": "compound",
    },
    "osmiridium": {
        "name": "🔷 Osmiridium",
        "description": "Osmium and iridium alloy.",
        "category": "compound",
    },
    "cryo_cell": {
        "name": "❄️ Cryo Cell",
        "description": "Sub-zero containment cell.",
        "category": "compound",
    },
    "lithium_battery": {
        "name": "🔋 Lithium Battery",
        "description": "High-density power cell.",
        "category": "compound",
    },
    "lutetium_alloy": {
        "name": "🪨 Lutetium Alloy",
        "description": "Heavy rare-earth plate.",
        "category": "compound",
    },
    "radium_cell": {
        "name": "☢️ Radium Cell",
        "description": "Shielded isotope power unit.",
        "category": "compound",
    },
    "starium_plate": {
        "name": "✨ Starium Plate",
        "description": "Pressed starium sheeting.",
        "category": "compound",
    },
    "comettium_rod": {
        "name": "☄️ Comettium Rod",
        "description": "Refined super comettium bar.",
        "category": "compound",
    },
    "neutron_plate": {
        "name": "⚫ Neutronium",
        "description": "Degenerate-density plating.",
        "category": "compound",
    },
}

REFINERY_RECIPES: dict[str, dict[str, Any]] = {
    # ── Autoroll Clover Fuels (fresh + depleted recycling) ──
    "cfuel_mk1_recipe": {
        "name": "Clover Fuel Mk. I",
        "tab": "autoroll_fuel",
        "input": {"clovers": 10, "steel": 1},
        "output": {"cfuel_mk1": 1},
        "base_time": 60,
        "min_fuel_tier": 1,
        "refinery_tier": 1,
    },
    "cfuel_mk2_recipe": {
        "name": "Clover Fuel Mk. II",
        "tab": "autoroll_fuel",
        "input": {"clovers": 75, "darkness": 10, "infrared": 10, "light": 4},
        "output": {"cfuel_mk2": 5},
        "base_time": 240,
        "min_fuel_tier": 2,
        "refinery_tier": 2,
    },
    "cfuel_mk2_recycle": {
        "name": "Recycle Mk. I -> Mk. II",
        "tab": "autoroll_fuel",
        "input": {
            "clovers": 40,
            "cfuel_mk1_depleted": 10,
            "darkness": 2,
            "infrared": 2,
            "light": 1,
        },
        "output": {"cfuel_mk2": 5},
        "base_time": 120,
        "min_fuel_tier": 2,
        "refinery_tier": 2,
    },
    "cfuel_mk3_recipe": {
        "name": "Clover Fuel Mk. III",
        "tab": "autoroll_fuel",
        "input": {"clovers": 120, "quasar": 2, "entropy": 2},
        "output": {"cfuel_mk3": 5},
        "base_time": 360,
        "min_fuel_tier": 3,
        "refinery_tier": 3,
    },
    "cfuel_mk3_recycle": {
        "name": "Recycle Mk. II -> Mk. III",
        "tab": "autoroll_fuel",
        "input": {"clovers": 60, "cfuel_mk2_depleted": 5, "quasar": 1, "entropy": 1},
        "output": {"cfuel_mk3": 5},
        "base_time": 180,
        "min_fuel_tier": 3,
        "refinery_tier": 3,
    },
    "cfuel_mk4_recipe": {
        "name": "Clover Fuel Mk. IV",
        "tab": "autoroll_fuel",
        "input": {"clovers": 150, "osmium": 3, "iridium": 2},
        "output": {"cfuel_mk4": 5},
        "base_time": 480,
        "min_fuel_tier": 4,
        "refinery_tier": 4,
    },
    "cfuel_mk4_recycle": {
        "name": "Recycle Mk. III -> Mk. IV",
        "tab": "autoroll_fuel",
        "input": {"clovers": 75, "cfuel_mk3_depleted": 5, "osmium": 1, "iridium": 1},
        "output": {"cfuel_mk4": 5},
        "base_time": 240,
        "min_fuel_tier": 4,
        "refinery_tier": 4,
    },
    "cfuel_mk5_recipe": {
        "name": "Clover Fuel Mk. V",
        "tab": "autoroll_fuel",
        "input": {"clovers": 180, "carbon": 4, "oxygen": 4, "scalar": 2},
        "output": {"cfuel_mk5": 5},
        "base_time": 600,
        "min_fuel_tier": 5,
        "refinery_tier": 5,
    },
    "cfuel_mk5_recycle": {
        "name": "Recycle Mk. IV -> Mk. V",
        "tab": "autoroll_fuel",
        "input": {"clovers": 90, "cfuel_mk4_depleted": 5, "carbon": 2, "scalar": 1},
        "output": {"cfuel_mk5": 5},
        "base_time": 300,
        "min_fuel_tier": 5,
        "refinery_tier": 5,
    },
    "cfuel_mk6_recipe": {
        "name": "Clover Fuel Mk. VI",
        "tab": "autoroll_fuel",
        "input": {"clovers": 200, "acceleratium": 3, "radium": 2, "aquatic": 1},
        "output": {"cfuel_mk6": 5},
        "base_time": 720,
        "min_fuel_tier": 6,
        "refinery_tier": 6,
    },
    "cfuel_mk6_recycle": {
        "name": "Recycle Mk. V -> Mk. VI",
        "tab": "autoroll_fuel",
        "input": {"clovers": 100, "cfuel_mk5_depleted": 5, "acceleratium": 1, "radium": 1},
        "output": {"cfuel_mk6": 5},
        "base_time": 360,
        "min_fuel_tier": 6,
        "refinery_tier": 6,
    },
    "cfuel_mk6_reenrich": {
        "name": "Re-enrich Mk. VI",
        "tab": "autoroll_fuel",
        "input": {"clovers": 80, "cfuel_mk6_depleted": 5, "radium": 1},
        "output": {"cfuel_mk6": 5},
        "base_time": 240,
        "min_fuel_tier": 7,
        "refinery_tier": 7,
    },
    # ── Compounds (T1 - T7) ──
    "cast_iron_recipe": {
        "name": "Cast Iron Smelting",
        "tab": "compounds",
        "input": {"steel": 2, "coal": 1},
        "output": {"cast_iron": 2},
        "base_time": 180,
        "min_fuel_tier": 1,
        "refinery_tier": 1,
    },
    "cast_iron_bulk": {
        "name": "Cast Iron Bulk",
        "tab": "compounds",
        "input": {"steel": 20, "carbon": 2, "oxygen": 1},
        "output": {"cast_iron": 20},
        "base_time": 120,
        "min_fuel_tier": 5,
        "refinery_tier": 5,
    },
    "coke_recipe": {
        "name": "Coal Coking",
        "tab": "compounds",
        "input": {"coal": 4, "hot": 20},
        "output": {"coke": 2},
        "base_time": 120,
        "min_fuel_tier": 1,
        "refinery_tier": 1,
    },
    "lead_glass_recipe": {
        "name": "Leaded Glass",
        "tab": "compounds",
        "input": {"darkness": 4, "light": 4, "radioactive": 2},
        "output": {"lead_glass": 2},
        "base_time": 240,
        "min_fuel_tier": 2,
        "refinery_tier": 2,
    },
    "solder_recipe": {
        "name": "Industrial Solder",
        "tab": "compounds",
        "input": {"cast_iron": 3, "galactic": 2, "temporal": 1},
        "output": {"solder": 2},
        "base_time": 300,
        "min_fuel_tier": 2,
        "refinery_tier": 2,
    },
    "carbide_recipe": {
        "name": "Tungsten Carbide",
        "tab": "compounds",
        "input": {"cast_iron": 2, "quasar": 2, "baryonic": 1},
        "output": {"carbide": 2},
        "base_time": 360,
        "min_fuel_tier": 3,
        "refinery_tier": 3,
    },
    "heavy_water_recipe": {
        "name": "Heavy Water",
        "tab": "compounds",
        "input": {"matter": 3, "dark_matter": 2, "uu_matter": 2},
        "output": {"heavy_water": 2},
        "base_time": 420,
        "min_fuel_tier": 3,
        "refinery_tier": 3,
    },
    "osmiridium_recipe": {
        "name": "Osmiridium Alloy",
        "tab": "compounds",
        "input": {"osmium": 2, "iridium": 2},
        "output": {"osmiridium": 2},
        "base_time": 480,
        "min_fuel_tier": 4,
        "refinery_tier": 4,
    },
    "cryo_cell_recipe": {
        "name": "Cryo Cell",
        "tab": "compounds",
        "input": {"heavy_water": 2, "cryogenesis": 2, "frozen_gem": 1},
        "output": {"cryo_cell": 2},
        "base_time": 540,
        "min_fuel_tier": 4,
        "refinery_tier": 4,
    },
    "lithium_battery_recipe": {
        "name": "Lithium Battery",
        "tab": "compounds",
        "input": {"lithium": 3, "carbon": 2, "fluorine": 2},
        "output": {"lithium_battery": 2},
        "base_time": 600,
        "min_fuel_tier": 5,
        "refinery_tier": 5,
    },
    "lutetium_alloy_recipe": {
        "name": "Lutetium Alloy",
        "tab": "compounds",
        "input": {"osmiridium": 2, "lutetium": 2, "scalar": 1},
        "output": {"lutetium_alloy": 2},
        "base_time": 660,
        "min_fuel_tier": 5,
        "refinery_tier": 5,
    },
    "radium_cell_recipe": {
        "name": "Radium Cell",
        "tab": "compounds",
        "input": {"lithium_battery": 2, "radium": 2, "galactic_lead": 2},
        "output": {"radium_cell": 2},
        "base_time": 720,
        "min_fuel_tier": 6,
        "refinery_tier": 6,
    },
    "starium_plate_recipe": {
        "name": "Starium Plate",
        "tab": "compounds",
        "input": {"lutetium_alloy": 2, "starium": 2, "plasmatium": 1},
        "output": {"starium_plate": 2},
        "base_time": 780,
        "min_fuel_tier": 6,
        "refinery_tier": 6,
    },
    "comettium_rod_recipe": {
        "name": "Comettium Rod",
        "tab": "compounds",
        "input": {"starium_plate": 2, "super_comettium": 2, "wow": 1},
        "output": {"comettium_rod": 2},
        "base_time": 900,
        "min_fuel_tier": 7,
        "refinery_tier": 7,
    },
    "neutron_plate_recipe": {
        "name": "Neutronium",
        "tab": "compounds",
        "input": {"radium_cell": 2, "ton618": 1, "octessence": 1},
        "output": {"neutron_plate": 2},
        "base_time": 960,
        "min_fuel_tier": 7,
        "refinery_tier": 7,
    },
}

FORGE_RECIPES: dict[str, dict[str, Any]] = {
    "forge_fuel_t2": {
        "name": "⛽ Diesel (T2)",
        "input": {"ref_fuel_t1": 4, "coal": 2, "charge": 1},
        "output": {"ref_fuel_t2": 2},
        "base_time": 120,
        "min_forge_tier": 1,
        "output_fuel_tier": 2,
    },
    "forge_fuel_t3": {
        "name": "🔥 Kerosene (T3)",
        "input": {"ref_fuel_t2": 4, "infrared": 3, "radioactive": 1},
        "output": {"ref_fuel_t3": 2},
        "base_time": 240,
        "min_forge_tier": 2,
        "output_fuel_tier": 3,
    },
    "forge_fuel_t4": {
        "name": "🧪 Hydrazine (T4)",
        "input": {"ref_fuel_t3": 4, "quasar": 2, "baryonic": 1},
        "output": {"ref_fuel_t4": 2},
        "base_time": 360,
        "min_forge_tier": 3,
        "output_fuel_tier": 4,
    },
    "forge_fuel_t5": {
        "name": "❄️ Liquid Hydrogen (T5)",
        "input": {"ref_fuel_t4": 4, "plasmatic": 2, "hydrogen": 1},
        "output": {"ref_fuel_t5": 2},
        "base_time": 480,
        "min_forge_tier": 4,
        "output_fuel_tier": 5,
    },
    "forge_fuel_t6": {
        "name": "⚛️ Deuterium (T6)",
        "input": {"ref_fuel_t5": 4, "helium": 2, "neon": 2, "radium": 1},
        "output": {"ref_fuel_t6": 2},
        "base_time": 600,
        "min_forge_tier": 5,
        "output_fuel_tier": 6,
    },
    "forge_fuel_t7": {
        "name": "🔶 Antimatter Fuel (T7)",
        "input": {"ref_fuel_t6": 4, "antimatter": 3, "plasmatium": 2, "super_comettium": 1},
        "output": {"ref_fuel_t7": 2},
        "base_time": 720,
        "min_forge_tier": 6,
        "output_fuel_tier": 7,
    },
}


def get_item_display_name(item_key: str) -> str:
    """Resolves a currency, industrial item, or rarity ID to a clean display label."""
    if item_key == "clovers":
        return "☘ Clovers"
    if item_key in ITEM_DATA:
        return ITEM_DATA[item_key]["name"]
    from systems.game.raritylist import RARITIES

    for name, _, rid in RARITIES:
        if rid == item_key or name == item_key:
            return name
    return item_key.replace("_", " ").title()
