# Plans

| | **Free** | **Pro** | **Company** |
|---|---|---|---|
| Who | everyone, including engineers at work | engineers who use it every day | teams and departments |
| Price (ILS, before VAT) | free | 99 / month or 990 / year, 14-day free trial | 30-day paid pilot 4,900, then 249 per user / month (yearly, from 3 users) + setup by quote |
| Parametric parts, assemblies, verification, update in place | ✅ | ✅ | ✅ |
| Drawings, BOM, PDF / DXF, engineering checks, 3D printing | ✅ | ✅ | ✅ |
| Pre-release design check (one result card), BOM straight to Excel, calculations with formula and source | ✅ | ✅ | ✅ |
| Claude tab inside SolidWorks, day log, Hebrew / English | ✅ | ✅ | ✅ |
| **Sheet metal**: base + edge flanges, flat pattern, bend table / K-factor, DXF for cutting with bend lines | | ✅ | ✅ |
| **DXF → flat parts**: build sheet-metal parts from a DXF | | ✅ | ✅ |
| **Exploded views**: explode steps with no overlap, exploded drawing view with BOM and balloons | | ✅ | ✅ |
| **Interactive 3D viewer**: one HTML file for customers and the floor (rotate, explode, section, parts list, measure, notes), works offline, also on a phone | | ✅ | ✅ |
| **Ready for manufacturing**: DFM check (bend / hole / radius / thickness rules, your shop's rules), cost estimate, nesting on a plate | | ✅ | ✅ |
| **Stress analysis**: hand calculation of beams (stress, deflection, factor of safety); full static study with your SolidWorks Simulation licence | | ✅ | ✅ |
| **Manufacturing package**: STEP + PDF + DXF + BOM (Excel) ready for the supplier | | ✅ | ✅ |
| **Advanced drawings**: full assembly drawing set, revision table, auto title block | | ✅ | ✅ |
| **Whole-project update** across hundreds of files, resume after a crash | | ✅ | ✅ |
| **New project in one command**, weekly / monthly report and a monthly "what was done" report from the day log | | ✅ | ✅ |
| **Parallel agents** in the Claude tab | up to 3 | up to 8 | up to 8 |
| Early access and priority support | | ✅ | ✅ |
| Your company's templates, materials, standards and title block built in | | | ✅ |
| Licenses for the whole team, central management | | | ✅ |
| Training and installation for the department, support agreement | | | ✅ |
| Server inside your own network | | | option |

Pro features are delivered to subscribers automatically and added continuously; each one ships after it is tested
on a live SolidWorks with numbers checked.

**Available today:** DXF → flat part; sheet metal (base and edge flanges, flat pattern equal to the hand calculation,
DXF with bend lines); exploded views and exploded drawings; interactive 3D viewer (HTML) exported from your assembly;
DFM check read straight from your sheet-metal part; manufacturing package (STEP + PDF drawings + flat DXF + BOM in
Excel + cover page, zipped per revision); cost estimate; nesting of flat parts on a plate (rectangular); beam stress hand calculation; weekly /
monthly reports; 8 parallel agents.

**Coming soon:** full stress study in SolidWorks Simulation, advanced drawing sets, true-shape nesting,
whole-project update.

**Pro:** start the 14-day trial from the Claude tab in SolidWorks (**Upgrade to Pro**).

**Company: a 30-day paid pilot.** For 4,900 ILS (before VAT) we install it on up to 3 PCs, set up your template,
materials, bend table and title block, and run 2 of your real weekly jobs with you, measuring the time before and after.
You get a report at the end. The pilot fee is credited in full if you continue to a yearly team licence within 30 days.
Full setup in your company's standards (templates, DFM rules of your shop, PDM) is quoted separately, typically
8,000 to 25,000 ILS. To start, message **[Yanir Bar Hazan on LinkedIn](https://www.linkedin.com/in/yanir-hazan)** with
your company name and roughly how many engineers will use it.

## License in one line
The free version is under [PolyForm Shield 1.0.0](LICENSE): use it anywhere, including at work. Do not sell it or
build a competing product from it. Pro and company features are a separate commercial service.

## Activating Pro
No key to copy: in SolidWorks, Claude tab -> **Upgrade to Pro** -> the email you will pay with -> pay. Pro turns on
on that PC by itself a few seconds after the payment. Without the tab:
```
python "%USERPROFILE%\.claude\skills\solidworks-api\scripts\pro_license.py" buy you@example.com
```
Pro works on 2 PCs (the second one: the same steps with the same email before paying; later on, ask support), and
is tied to the PC itself - a copied settings file does not carry it. Pro keeps working offline for up to a month while
subscribed, and for 7 days after a missed payment, then the Pro tools lock until the subscription is renewed. The free
version keeps working.
