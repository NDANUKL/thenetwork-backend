"""Published Diaspora Desk service rates in USD, before VAT."""
from fieldpulse.payment_rules import money
from fieldpulse.project_contract import REQUEST_TYPES

USD_PRICING = "Live - USD project pricing"
MANUAL_CODE = "CUSTOM"
SERVICES = {
    "land_property_check": (
        ("LAND-LOCATION", "Confirm plot existence and location", 120),
        ("LAND-CONDITION", "Check occupation, development and condition", 130),
        ("LAND-PREBUY", "Pre-purchase property visit", 180),
        ("LAND-REPEAT", "Repeat property visit", 55),
    ),
    "business_asset_check": (
        ("BIZ-OPEN", "Confirm business exists and is trading", 120),
        ("BIZ-EQUIPMENT", "Verify a vehicle or equipment", 120),
        ("BIZ-FUNDED", "Verify an asset you paid for", 130),
        ("BIZ-REPEAT", "Repeat business or asset visit", 60),
    ),
    "construction_progress": (
        ("BUILD-MILESTONE", "Verify a construction milestone", 150),
        ("BUILD-MEDIA", "Photo and video progress update", 150),
        ("BUILD-SPEND", "Compare spend with visible progress", 200),
        ("BUILD-REPEAT", "Scheduled construction progress visit", 120),
    ),
    "custom_ground_verification": (
        ("GROUND-FEES", "Confirm school fee payment", 90),
        ("GROUND-ENROLMENT", "Verify adult attendance or enrolment with consent", 120),
        ("GROUND-CLINIC", "Verify an adult clinic visit with consent", 120),
        ("GROUND-DOCUMENT", "Verify a document or receipt", 90),
        ("GROUND-ONSITE", "On-site check for a specific request", 120),
    ),
}


def project_services(project, request):
    category = project.get("service_category") or request.get("category")
    if not category:
        category = next((code for code, label in REQUEST_TYPES.items()
                         if label == project.get("request_type")), None)
    return [
        (code, description, rate)
        for code, description, rate in SERVICES.get(category, ())
        if not code.endswith("-REPEAT") or request.get("recurring_occurrence")
    ]


def item_price(item, project, request):
    code = item.get("service_code")
    if code == MANUAL_CODE:
        rate = money(item.get("manual_rate"))
        if not rate:
            raise ValueError("Enter a positive custom price")
        return "Custom price", rate
    for option, description, rate in project_services(project, request):
        if code == option:
            item.manual_rate = 0
            return description, money(rate)
    raise ValueError("Choose a service for this project or enter a custom price")
