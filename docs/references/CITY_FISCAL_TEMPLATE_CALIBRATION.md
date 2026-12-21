# Calibration against the City of Fairfax fiscal impact template

Written 2026-12-20. The City of Fairfax attaches a staff "Fiscal Impact
Estimate Template" worksheet to rezoning staff reports. This page records
what those worksheets assume, how the impact model's output compared before
calibration, and the parameter changes made to close the gaps. Code:
`ingestion/src/councilhound/impact/modules/economic.py` and `fiscal.py`.

The city's method is a per-household average-cost worksheet, not a spatial
model. It is the only published local benchmark, so it is used here as a
sanity range, not as ground truth. Where the city's figure is dated (2018
worksheets) the calibration uses current Census and assessment data instead.

## What the city's worksheets assume

| Input | City value | Source worksheet years |
|---|---|---|
| Household income, condo | $79k (2018), $110k (2023) | 2018, 2023 |
| Household income, townhouse | $105k (2018) | 2018 |
| Share of income spent on retail | 20% | all |
| Share of income spent in restaurants | 5% | all |
| Share of that spending made in the city | 35% restaurants, 35-40% retail | all |
| Students per unit, townhouse | 0.22 | 2018, 2023 |
| Students per unit, apartment | 0.10-0.123 | 2018, 2023 |
| Students per unit, condo | 0.062-0.075 | 2018, 2023 |
| Cost per student | $14,838 (FY18), $17,672 (FY23) | |
| Vehicle (personal property) tax per household | $800-840 | |
| Townhouse value | $710-790k (2018), $800-880k (2023) | |
| Retail building value | $450-550 per sq ft | |

A staff report for the Davies property counted 27 students for 276 units
(0.098 per unit).

## What the model produced before calibration (21 published analyses)

- Household income of new residents: $184-263k (tract mean times a 12.5%
  new-construction premium). City: $79-110k. Census ACS city median: $132,774.
- Share of spending landing inside the city: 54-68%. City: 35-40%.
- In-city spending per household: about $23k. City: about $9.6-10.3k.
- Students: low for rental apartments and townhouses (one rate for all
  multifamily).
- Three sites (Paul VI, Breezeway, Fairfax Presbyterian) showed the wrong
  sign on net fiscal impact because of the starting-tax baseline.
- 26% of walked dollars went to businesses more than a mile away (42-44%
  for Northfax sites). National travel survey: 8.5% of meal walks and about
  12% of shopping walks exceed a mile (Yang and Diez-Roux 2012, NHTS;
  median walk is 10 minutes, 0.5 mile).

## Changes

### `new_household_income` (replaces tract income and `income_premium_new_construction`)
Set by home type and blended by unit count: rental flat $120k (95-145k),
for-sale flat $160k (125-200k), townhouse $200k (160-250k), affordable unit
$75k (60-90k). ESTIMATE. Anchors: city worksheets ($110k condo in 2023),
ACS city median household income $132,774 and median rent $2,122 (a new
rental at $2,600-3,000 implies about $105-120k at 30% of income).

### `local_store_share` = 0.85 (0.75-0.90)
Share of shop spending made in physical stores. Census quarterly retail
e-commerce report: e-commerce was 17.9% of retail sales in Q3 2026. Applies
to grocery, comparison and convenience retail only, not dining or services.
Online orders are still taxed at the delivery address, so the fiscal
module adds them back to the sales tax base in full.

### `near_home_spend_share` = 0.70 (0.60-0.80)
Share of in-person spending made at businesses in the study area. ESTIMATE,
calibrated. The Huff run places every dollar on a business in or just
around the city, so it cannot represent spending near work, on trips, or at
regional destinations (Tysons, Fair Oaks, Mosaic). Trial runs on the Davies
site showed the drive-time decay cannot stand in for this: `BETA_DRIVE` at
0.15, 0.10, 0.05 and 0.03 gave in-city shares of about 0.60, 0.57, 0.54 and
0.52. `BETA_DRIVE` therefore stays at 0.15 and this share takes the model's
in-city figure to about 40%, the top of the city's 35-40% range. The
"In-city capture share" metrics are now a share of all in-person spending,
which makes them directly comparable to the city's worksheet line.

### `walk_penalty_outside_centers` = 2.0 (1.5-2.5)
Each minute walked on a street segment outside the city's Activity Centers
counts as this many minutes when choosing where and how to go. Inside a
center a minute is a minute. The land between the centers is mostly
suburban arterials and parking lots, and residents rarely walk between
centers. Polygons: the city's Activity Centers layer
(`ActivityCenters_merged`, six centers; County Courthouse and Old Town
share an edge and are treated as one district). Tuned on trial runs so the
share of walked dollars going more than a mile falls near the national
survey figure:

| Penalty | Davies, share over 1 mile | WillowWood, share over 1 mile |
|---|---|---|
| 1.0 (none) | 27% | 43% |
| 1.75 | 9% | 20% |
| 2.0 | 6% | about 15% |
| 2.5 | 3% | 9% |

A jurisdiction with no activity-centers layer gets no penalty.

### Students per unit by home type
Rental flats 0.10 (0.06-0.14), for-sale flats 0.07 (0.04-0.10), townhouses
0.22 (0.15-0.30), blended by unit count. From the city's worksheets.

### Townhouses
`ProposedProgram.townhouse_units` splits a project into flats and
townhouses. Townhouse value defaults to $850k (700k-1.0M) from the city's
2023 worksheets when no townhouse comparables are found; household size
2.7 (2.3-3.1).

### `commercial_value_per_sqft` = 450 (350-550)
From the city's $450-550 worksheet range, with the low end widened for
older space.

### Starting tax baseline
- `ExistingConditions.tax_exempt` sets current tax to $0 (churches,
  schools).
- A site already under construction or complete, whose current assessment
  is at least half the projected value, is treated as already rebuilt: the
  roll reflects the new project, so no baseline is subtracted.

## Known remaining differences

- The city uses average cost per household for services; the model uses
  marginal cost with a school split. Net fiscal figures will differ by
  design.
- Spending per household is still above the city's because the model's
  household incomes are current and the city's 2018 figures are not.

## The template's vehicle tax is out of date

The template computes vehicle tax per household as "FY14 Adopted Total"
$7,599,000 / 9,000 households = $800-840. Current inputs:

- FY 2027 adopted General Fund Revenue Detail: Personal Property
  $13,605,995 (411210 PP Current $12,800,995; 411213 Delinquent $530,000;
  411312 PSC PP $275,000) and 412013 Motor Vehicle Licenses $750,000.
  Source: FY 2027 Adopted Budget book,
  https://fairfaxva.openbook.questica.com/#/budget-book/DA69D212-C02F-47F4-B92F-771352A43BB4
- Households: 9,158 (Census QuickFacts, ACS 2019-2023).

The same division gives $1,568 per household. That is a ceiling: the
personal property total includes business tangible property and the budget
does not split it out. An ESTIMATE for household vehicles alone is about
$1,100 (1.8 vehicles x $14,000 x 4.13% + $33 fee per vehicle). The model's
rough estimate for multifamily households was $809 (1.4 vehicles), so the
city's published ranges understate vehicle tax by roughly $280-750 per
home relative to current figures. `personal_property_per_household` is
left unpinned because the residential share of the levy is not published.

### `vehicles_per_household` = 1.8 flats (1.4-2.2), 2.0 townhouses (1.6-2.4)
Raised from 1.4 on 2026-12-20, and the $33 registration fee
(`tax.vehicle_registration_fee`) is now counted as its own revenue line.
A household of flats now yields 1.8 x $14,000 x 4.13% + 1.8 x $33 = $1,100
a year, up from $809. ESTIMATE: 1.8 is the citywide all-tenure average and
new apartments may hold fewer vehicles, which the low bound of 1.4 covers.
