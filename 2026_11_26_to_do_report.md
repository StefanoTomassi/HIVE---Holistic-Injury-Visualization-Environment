# Software Modification Tasks

Add tasks under the relevant chapter. For each task, describe the requested change and any expected behavior or constraints. The agent should inspect the existing project and implement the listed tasks.

*All the reports of the following fixes has been done using the data extracted from the simulation present in the shared area*

> **Answers (updated 2026-11-30).** The numbers below come from two runs, both analysed with the updated code:
> - **Old run:** the run from the shared area, `TestModel/runs/02_reference/run_2104316`. Its nodout was written every 1 ms.
> - **New run:** `TestModel/runs/02_reference/run_2179624`, finished on 30 Nov 2026: settle 0-150 ms, rest 150-200 ms, then a 40 km/h frontal crash from 200 to 500 ms, with a 6/9 kN load limiter. Its nodout, secforc, sbtout and abstat are written every 0.1 ms.
>
> **Data path.** Dynasaur now reads every binout output it supports: nodout, secforc, sbtout, rcforc, abstat, glstat and matsum. HIVE computes with Dynasaur's CSVs. HIVE reads only what Dynasaur cannot:
> - the d3plot (neck ligament strain);
> - the keyword files;
> - d3hsp (head mass, run information);
> - the sbtout slip-ring belt forces `ring_fb1`/`ring_fb2`. Dynasaur's SLIP_RING object offers only `ring_slip`.
>
> Note that Dynasaur interpolates every curve onto its own uniform time grid, starting at 0 ms with one point fewer. On smooth signals this changes values by 0.3 % or less. On sharp spikes the peak can be lower, e.g. −6.6 % for the airbag pressure spike right after firing.

## 1. Injury Criteria Fixes

- [x] **Task:** values in the summary are not assessed
	- **Details / expected behavior:** The HIC and other values are not calculated, issues might come from:
    	1. Acceleration on CoG of head not requested
    	2. Formulation in Dynasaur not asked
    	3. Taking the data from Dynasaur
    	4. The binout has a frequency lower than the one required for the calculation
	- **Answer:** The cause is **point 4**. Points 1-3 were fine:
		1. The VIVA+ history node `HE-Head-CoG-Accelerometer-Global` is in the model.
		2. HIC15 is requested from Dynasaur.
		3. Dynasaur did calculate the value.

		HIC is filtered with CFC 1000, and SAE J211-1 requires at least 10 samples per CFC hertz. CFC 1000 therefore needs a sample every 0.1 ms, but the old run wrote nodout only every 1 ms, so HIVE hid such values as not valid. The old run gives HIC15 = 2390 and a peak head acceleration of 195 g. In that run the head hits the instrument panel.
		- **Changed:**
			- A value from data saved too rarely is now **shown, marked "not valid (nodout saved every 1 ms; CFC 1000 needs 0.1 ms or less)"**. No risk or verdict is given for it.
			- The page also lists **what to change in the model**. For the old run:
				- `*DATABASE_NODOUT`: set DT to 0.1 ms or less, for HIC, head and pelvis acceleration, NIC and the calculated Nij;
				- `*DATABASE_CROSS_SECTION` + `*DATABASE_SECFORC`: needed for the femur and lumbar load cells;
				- `*DATABASE_BINARY_D3PLOT`: needed for the neck ligament strain. The old run folder has no d3plot. The binout cannot replace it, because none of the 2,778 VIVA+ ligament shells are in the `elout` shell history and none of their 3,711 nodes are in `nodout`.
		- **New run:** all values are valid. HIC15 = 298 (0.9 % chance of AIS3+) and the peak head acceleration is 126 g, now without head contact with the instrument panel.
		- **CFC 1000 or CFC 100?** CFC 1000 is the standard filter for head acceleration and HIC (SAE J211-1, FMVSS 208). J211 defines only CFC 60, 180, 600 and 1000, so there is no CFC 100. A lower filter would also not repair 1 ms data: 1 ms output is enough only for CFC 60 channels, such as belt forces.

- [x] **Task:** AIS barplot in the summary
	- **Details / expected behavior:** I cannot pan on the single bar of the plot. Also, if the HIC is calculated, will there be a different bar group as for (BRain (VIVA+ Damage))?
    The color seems wrong to me, especially if compared with the description present in the info button
	- **Answer:**
		- **Pan:** dragging the chart now pans, and the y axis can still be zoomed. Before, the Plotly default was "zoom box".
		- **HIC group:** yes. "Head (HIC)" is its own bar group next to "Brain (VIVA+ DAMAGE)", with AIS2+ and AIS3+ bars. It was missing only because HIC was not valid in the old run.
		- **Colours:** the AIS levels used orange and red, the same colours as the risk bands behind the bars. The bars now use one colour family: light blue for AIS1+ to dark purple for AIS4+. The info text names both scales: bar colour is the severity, background is the risk level.
		- **Also fixed:** the chart could collapse and draw over the table below it.

- [x] **Task:** AIS barplot in the summary
	- **Details / expected behavior:** I cannot pan on the single bar of the plot. Also, if the HIC is calculated, will there be a different bar group as for (BRain (VIVA+ Damage))?
	- **Answer:** this is the same as the task above.

- [x] **Task:** Peak head acceleration
	- **Details / expected behavior:** Why is it displayed a plot of the head acceleration but the peak head acceleration in the summary of the head is not present?
	- **Answer:** The curve and the peak come from the same signal. The peak was hidden because the 1 ms output is too coarse for CFC 1000, while the plot was not filtered. The Head card now always lists "Peak head acceleration". It is marked "not valid" when the output rate is too low, as in the old run (195 g). In the new run it is valid (126 g).

- [x] **Task:** Neck injury criterion
	- **Details / expected behavior:** Why is it present a plot of the NIC if there is n/a on top summary? Also, values seems a bit high, and the NIC tolerance is not correct as far as I know, revise this part
	- **Answer:**
		- **n/a with a plot:** same cause as above. NIC uses the head at CFC 180, which needs 0.56 ms or less, but the old run had 1 ms output. NIC is now shown marked "not valid".
		- **Values high:** old run 203 m²/s², new run 55 m²/s². NIC = 0.2 · a_rel + v_rel² (Boström 1996). The old run's maximum comes at the head-to-panel impact, where the 0.2 · a_rel term makes up most of the value. NIC was developed for rear impacts, so in a frontal crash it is indicative only.
		- **Tolerance:** HIVE used Boström's proposed 15 m²/s². It now uses the Euro NCAP rear-impact limits from the Crash Protection Rear Impact Protocol v1.2 (July 2026), sec. 3.1.2, high severity pulse:
			- higher performance limit: 13 m²/s²;
			- lower performance limit: 23 m²/s².

		  For reference, the mid severity pulse limits are 11 and 24 m²/s².
		- **Neck verdict:** in a frontal crash the Neck card now takes its verdict from **Nij** (FMVSS 208), and NIC is a secondary line. In the new run the measured Nij is 0.17, within the limit of 1.0. The old run has no neck load cell, so its Nij is calculated from head motion; it is 1.56 and also not valid because of the 1 ms output.

- [x] **Task:** Ribs fracture values
	- **Details / expected behavior:** rib part groups not found. Furthermore, remove the occupant age. The rib material charachteristics is computed from the solver through the age parameter, it is an input file and should not be changed.
	- **Answer:**
		- **Rib groups:** I reproduced the message. It appears when the chosen model folder holds only the run, for example `runs/02_reference/run_2104316`. The rib groups come from the VIVA+ ID file `00_vivaplus_IDs.def` in `vivaplus/model/postprocess/Dynasaur`, and HIVE looked for it only in the chosen folders. HIVE now also looks next to the VIVA+ include files, so it finds the file (110 groups, 24 of them ribs). If the file is really missing, the message now says what to add.
		- **Age:** the age selector is removed. HIVE reads the age from the model's `*PARAMETER R AGE` (here 50, in `vivaplus-50M_out.key`) and uses it for the rib fracture risk (Larsson 2021). HIVE never changes the input files.
		- **Results:**
			- new run: 1.7 broken ribs expected, 19 % chance of AIS3+ (3 or more broken ribs);
			- old run: 4.1 ribs, 90 %.

- [x] **Task:** Peak pelvis acceleration and thoracic spine in lower body
	- **Details / expected behavior:** Why is it displayed a plot of the pelvic acceleration but the peak pelvis acceleration in the summary of the pelvis is not present? Why is present the thoracic spine in the lower body?
	- **Answer:**
		- **Pelvis:** same cause as for HIC: CFC 1000 with 1 ms output. The Lower body card now always shows "Pelvis peak acceleration (acetabulum)", marked "not valid" in the old run (51 g). In the new run it is valid (55 g).
		- **Spine:** the thoracic spine was in Lower body only because its disc forces are read with the lower-body signals. It now has its own **Spine** section and summary card, together with the lumbar L2 load cell. New run: thoracic max tension 0.17 kN, max compression 0.42 kN, lumbar 0.50 kN. There is no injury limit for these in the human body model.

- [x] **Task:** Highest belt force
	- **Details / expected behavior:** Why is the highest belt force 4.9 kN but the peak occupant contact force is 13.4 kN? Seems a bit counter intuitive
	- **Answer:** The two values measure different things:
		- **The highest belt force** is the **tension** in one 1D belt element: the highest over all 1D elements, from sbtout.
		- **The contact force** is the **resultant contact force** between all belt webbing and the body (rcforc, "Seatbelt to Occupant").

		The belt wraps around the chest and the pelvis, so the body is pulled by every belt branch at once:

		| Belt branch | Old run (4.9 / 13.4 kN) | New run (4.5 / 10.6 kN) |
		|---|---|---|
		| Shoulder belt above the occupant | 4.8 kN | 4.5 kN |
		| Diagonal belt at the buckle tongue | 4.2 kN | 3.6 kN |
		| Lap belt at the buckle tongue | 4.2 kN | 3.6 kN |
		| Lap belt at the outboard anchor | 3.6 kN | 2.8 kN |

		Each wrap adds about 2 · T · sin(wrap angle / 2), plus friction. These peaks are not simultaneous, so their sum is only an upper bound. The info texts of both values now explain this.

## 2. Seatbelt Fix and Other Functions

- [x] **Task:** Signal browser retractor retractor force in engineering details
	- **Details / expected behavior:** What type of force is this?
	- **Answer:** It is the sbtout **retractor force**: the force the retractor applies to the webbing it pays out or pulls in. It matches the tension in the webbing next to the retractor; in the 27 Nov run it was 4.66 kN, against 4.63 kN in the B-pillar webbing element. In this model the retractor itself is locked (its loading curve reaches 100 kN at 1 mm). The load limiters are separate discrete springs: "Belt - Shoulder Force limiter" (element 1039404, curve 6 → 9 kN, knee at 6 kN / 25 mm) and "Belt - Lap force limiter" (element 1039401, knee at 3.6 kN / 1 mm).
		- **Load limiter, now read from the model.** HIVE takes each limiter's curve from the keywords (with the `*PARAMETER` values resolved) and its force and pay-out from deforc, through Dynasaur. Its nominal level is the knee of the curve. The limiter counts as engaged when its pay-out reaches the knee, and the charts mark that moment. Before, HIVE called the force "limiter level" wherever the retractor force was within 95 % of its peak, so it always reported a level (4.26 kN in this run).
		- **New run:** the shoulder limiter peaks at 4.49 kN with 17.4 mm pay-out, still on the rising part of its curve, so its 6 kN level is **not reached**. The lap limiter peaks at 2.75 kN, 0.8 mm, so its 3.6 kN level is not reached either.
		- **Pretensioner:** HIVE now takes the firing time from `*ELEMENT_SEATBELT_PRETENSIONER` and its time sensors: 210 ms (FTRIGG). The pull-in is counted from there: 54.9 mm by 222 ms. Before, any 1 mm of pull-in counted as firing, so it reported 6.4 ms, during the settle.

- [x] **Task:** Belt forces and energy dissipated along the fabric
	- **Details / expected behavior:** Usually also the force at the 1D seatbelt elements attached to the anchor are displayed. See if the modeling of the belt take it in consideration
	- Display the internal energy of the fabrics, also the sums of the internal energies should work well
	- **Answer:**
		- **Anchors in the model:**
			- the **outboard lap anchor** is a 1D element, 1074383, at the end of the lap 1D chain;
			- the **retractor** end is a 1D chain on the B-pillar;
			- the **buckle** is a 2D slip ring (node set 1000203), so there is no 1D element at the buckle. Its anchor load is given by the slip ring's belt forces on both sides.
		- **New "Belt force at the anchors" chart.** HIVE finds the anchor elements automatically as the free ends of the 1D belt chains. Ends joined to another 1D end, and ends at the 1D/2D transition, are excluded. Fixed IDs can be set in the belt dictionary (`anchors`). Peaks in the new run:

			| Anchor | Peak force |
			|---|---|
			| Outboard lap anchor | 2.76 kN |
			| Retractor | 4.35 kN |
			| Buckle tongue, each side | 3.60 kN |
		- **New "Internal energy of the belt webbing" chart.** It shows matsum per part and the summed curve. Peak per part in the new run:

			| Part | Peak internal energy |
			|---|---|
			| Diagonal 1011000 | 3 J |
			| Transition at buckle 1011010 | 66 J |
			| Lap 1011020 | 20 J |
			| 1D elements 1011200 | 14 J |

			The summed curve of the 2D parts peaks at 89 J. It is also shown on the seatbelt cards and on the compare page.

## 3. Airbag Implementation

- [x] **Task:** First implementation
	- **Details / expected behavior:** At the moment, plot just the following statistics:
      - Pressure
      - Internal energy
      - volume
      - contact force with the whole occupant
	- **Answer:**
		- **New section.** The new **Airbags** section, summary card and compare tab show four charts with one line per airbag: pressure, gas internal energy, volume, and the contact force with the whole occupant.
		- **Data sources:**
			- The airbags (`*AIRBAG_..._ID`) and their occupant contacts (`*CONTACT_..._ID` titled e.g. "Occupant to DAB") are found in the keywords. The contacts can be overridden in the belt dictionary (`airbag_contacts`).
			- Dynasaur reads abstat and rcforc.
			- The unit system is recognised from the initial atmospheric pressure, and the values are converted to kPa, J and L.
		- **Results for the new run:** all three airbags (DAB, SAB, IC) are found, and only the DAB deploys:

			| DAB value | Peak |
			|---|---|
			| Pressure | 6238 kPa absolute, at 213 ms, right after the 210 ms trigger, while the bag is still folded |
			| Volume | 60 L |
			| Gas internal energy | 25.2 kJ |
			| Contact force on the occupant | 5.07 kN, at 319 ms |

			The SAB and IC stay at atmospheric pressure. rcforc is written every 1 ms, so the contact force curve is coarser than the abstat curves (0.1 ms).
