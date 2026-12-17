"""Product-derived prompt planning regressions."""
from src.casting import local_casting
from src.models import ProductData
from src.product_brief import product_brief
from src.prompts import build_bundle


def bottle():
    return ProductData(
        asin="B0BOTTLE01",
        title=("AquaPeak Insulated Stainless Steel Water Bottle 1 Litre, "
               "24 Hrs Cold / 12 Hrs Hot, Leak-Proof Wide Mouth Flask with "
               "Carry Loop - Matte Charcoal"),
        category="Home & Kitchen > Drinkware > Bottles > Insulated Bottles",
        bullets=[
            "18/8 food-grade stainless steel with double-wall vacuum insulation "
            "keeps drinks cold for 24 hours and hot for 12 hours",
            "BPA-free leak-proof lid with silicone gasket and one-hand flip cap",
            "Wide 5.5 cm mouth fits ice cubes and makes cleaning easy",
            "Matte powder-coated sweat-free exterior with a soft carry loop",
        ],
        attributes={
            "Capacity": "1 Litre",
            "Material": "Stainless Steel",
            "Colour": "Matte Charcoal",
            "Insulation": "Double Wall Vacuum",
            "Lid Type": "Flip Top",
            "Dishwasher Safe": "Yes (bottle body only)",
        },
        variants=["Matte Charcoal", "Ocean Blue", "Sage Green"],
    )


def kurta():
    return ProductData(
        asin="B0KURTA001",
        title=("Women's Blue Floral Printed Cotton Kurta with Round Neck and "
               "3/4 Sleeves"),
        category="Clothing > Women > Kurtas",
        bullets=[
            "Pure cotton fabric with a soft hand feel",
            "Round neck with a straight hem and side slits",
            "3/4 sleeves and two side pockets",
            "Machine wash cold with similar colours",
        ],
        attributes={
            "Material": "Cotton",
            "Colour": "Blue",
            "Pattern": "Floral Printed",
            "Sleeve Type": "3/4 Sleeve",
            "Neck Type": "Round Neck",
            "Fit": "Regular Fit",
            "Length": "Knee Length",
            "Care Instructions": "Machine Wash",
        },
    )


def test_ambiguous_top_does_not_make_a_bottle_apparel(pipeline_config):
    product = bottle()
    casting = local_casting(product, pipeline_config)
    assert casting["model_required"] is False

    brief = product_brief(product, casting, pipeline_config)
    assert brief["kind"] == "hard_goods"
    assert brief["product_type"] == "water bottle"
    assert brief["details"] == {}


def test_visible_colour_ignores_other_sellable_variants(pipeline_config):
    product = bottle()
    brief = product_brief(product, local_casting(product, pipeline_config), pipeline_config)
    assert brief["colors"] == ["matte charcoal"]
    assert "blue" not in brief["colors"] and "sage" not in brief["colors"]


def test_dynamic_brief_extracts_listing_features_and_measurements(pipeline_config):
    product = bottle()
    brief = product_brief(product, local_casting(product, pipeline_config), pipeline_config)
    assert brief["subject"] == "matte charcoal 1 Litre food-grade stainless steel water bottle"
    assert any("leak-proof" in fact.lower() for fact in brief["usp_facts"])
    assert {"label": "Capacity", "value": "1 Litre"} in brief["measurements"]
    assert "dishwasher safe" in brief["care"]
    assert brief["contexts"][0].startswith("a bright gym setting")


def test_dynamic_prompt_uses_product_details_instead_of_static_bodies(pipeline_config):
    product = kurta()
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    hero = bundle[0]["prompt"]
    assert "blue cotton kurta" in hero
    for detail in ("round neck", "3/4 sleeve", "floral", "knee length", "cotton"):
        assert detail in hero
    assert "Show the entire garment on the established" in hero
    assert all(item["prompt_source"] == "product-data" for item in bundle)
    assert all(item["product_brief_version"] > 0 for item in bundle)
    assert "PRODUCT BRIEF (derived only from this listing" in hero


def test_macro_panel_keeps_sourced_care_and_measurements_as_data_only(pipeline_config):
    product = kurta()
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    brief = product_brief(product, local_casting(product, pipeline_config), pipeline_config)
    assert "machine wash" in brief["care"]
    assert any(item["value"] == "Knee Length" for item in brief["measurements"])
    macro = bundle[-1]["prompt"].split("SLOT REQUIREMENTS:")[1].split("BACKGROUND:")[0]
    assert "Tight macro detail shot" in macro
    assert "NO text overlays" in macro
    assert "NO measurement graphics" in macro


def shoes():
    return ProductData(
        asin="B0SHOES001",
        title="Campus Men Oxyfit (N) Walking Shoes",
        category="Shoes & Handbags > Men > Shoes > Walking Shoes",
        bullets=[
            "Lightweight mesh upper with a cushioned insole for all-day walking",
            "Durable rubber outsole with a grippy tread pattern",
            "Lace-up closure and a padded collar for a secure fit",
        ],
        attributes={
            "Material": "Mesh",
            "Colour": "Black",
            "Product Dimensions": "30.5 x 21.5 x 11.2 cm; 700 g",
            "Item Weight": "700 g",
            "Sole Material": "Rubber",
            "Closure Type": "Lace-Up",
        },
    )


def test_package_dimensions_are_not_visual_or_guide_claims(pipeline_config):
    product = shoes()
    brief = product_brief(product, local_casting(product, pipeline_config), pipeline_config)
    labels = {item["label"] for item in brief["measurements"]}
    assert "Product Dimensions" not in labels
    assert "30.5 x 21.5" not in brief["detail_line"]

    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    hero_body = bundle[0]["prompt"].split("SLOT REQUIREMENTS:")[1].split("BACKGROUND:")[0]
    assert "30.5 x 21.5" not in hero_body
    macro = bundle[-1]["prompt"].split("SLOT REQUIREMENTS:")[1].split("BACKGROUND:")[0]
    assert "30.5 x 21.5" not in macro
    assert "NO measurement graphics" in macro


def test_hard_goods_slot_language_is_not_bottle_specific(pipeline_config):
    product = shoes()
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    for item in bundle:
        body = item["prompt"].split("SLOT REQUIREMENTS:")[1].split("BACKGROUND:")[0]
        assert "ports" not in body and "lid, cap" not in body
        assert "the unchanged the" not in body


def test_kids_audience_is_phrased_naturally(pipeline_config):
    product = ProductData(
        asin="B0KIDS0001",
        title="Girls Cotton Printed Top",
        category="Clothing > Girls > Tops",
        attributes={"Material": "Cotton", "Colour": "Pink"},
    )
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    hero = bundle[0]["prompt"]
    assert "established child model (girls)" in hero
    assert "the unchanged the" not in hero


def test_new_model_identity_is_stable_per_asin_and_varies_between_products(pipeline_config):
    titles = {"title": "Women's cotton kurta", "category": "Clothing"}
    first = local_casting(ProductData(asin="B0IDENT001", **titles), pipeline_config)
    again = local_casting(ProductData(asin="B0IDENT001", **titles), pipeline_config)
    second = local_casting(ProductData(asin="B0IDENT002", **titles), pipeline_config)
    assert first["model_identity"] == again["model_identity"]
    assert first["model_identity"]["description"] != second["model_identity"]["description"]
    assert "newly cast" in first["model_card"]
    assert "Do not copy, resemble, morph or reuse any person" in first["model_card"]
    assert first["model_identity"]["description"] in first["model_card"]


def test_model_identity_is_absent_for_product_only_bundles(pipeline_config):
    casting = local_casting(bottle(), pipeline_config)
    assert casting["model_identity"] == {}
    assert "No people or human body parts" in casting["model_card"]


def test_apparel_prompts_carry_model_identity_and_anchor_rule(pipeline_config):
    product = kurta()
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    casting = local_casting(product, pipeline_config)
    identity = casting["model_identity"]["description"]
    for item in bundle:
        assert identity in item["prompt"]
        assert "MODEL REFERENCE RULE" in item["prompt"]
    hard_bundle, _ = build_bundle(bottle(), pipeline_config.asin_dir(bottle().asin), pipeline_config)
    assert "MODEL REFERENCE RULE" not in hard_bundle[0]["prompt"]


def test_empty_usp_and_macro_do_not_ask_for_unavailable_claims(pipeline_config):
    product = ProductData(
        asin="B0BARE0001",
        title="Walking Shoes",
        category="Shoes",
        attributes={
            "Product Dimensions": "30.5 x 21.5 x 11.2 cm; 700 g",
            "Customer Reviews": "4.2 out of 5 stars",
        },
    )
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    usp = bundle[-2]["prompt"]
    macro = bundle[-1]["prompt"].split("SLOT REQUIREMENTS:")[1].split("BACKGROUND:")[0]
    assert "no verified feature statements" in usp
    assert "feature labels taken only from these listing facts" not in usp
    assert "ONE focused close-up" in macro
    assert "NO text overlays" in macro
    assert "NO measurement graphics" in macro
    assert "30.5 x 21.5" not in macro


def test_dynamic_prompts_can_fall_back_to_template_bodies(pipeline_config):
    pipeline_config.data["studio"]["dynamic_prompts"] = False
    product = bottle()
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin), pipeline_config)
    assert all(item["prompt_source"] == "template" for item in bundle)
    assert all(item["product_brief_version"] == 0 for item in bundle)
    assert "PRODUCT BRIEF" not in bundle[0]["prompt"]
    assert "Front hero view on pure white" in bundle[0]["prompt"]
