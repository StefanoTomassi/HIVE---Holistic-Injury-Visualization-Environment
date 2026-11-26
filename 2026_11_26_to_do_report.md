# Software Modification Tasks

Add tasks under the relevant chapter. For each task, describe the requested change and any expected behavior or constraints. The agent should inspect the existing project and implement the listed tasks.

*All the reports of the following fixes has been done using the data extracted from the simulation present in the shared area*

## 1. Injury Criteria Fixes

- [ ] **Task:** values in the summary are not assessed
	- **Details / expected behavior:** The HIC and other values are not calculated, issues might come from:
    	1. Acceleration on CoG of head not requested
    	2. Formulation in Dynasaur not asked
    	3. Taking the data from Dynasaur
    	4. The binout has a frequency lower than the one required for the calculation
   
- [ ] **Task:** AIS barplot in the summary
	- **Details / expected behavior:** I cannot pan on the single bar of the plot. Also, if the HIC is calculated, will there be a different bar group as for (BRain (VIVA+ Damage))?
    The color seems wrong to me, especially if compared with the description present in the info button

- [ ] **Task:** AIS barplot in the summary
	- **Details / expected behavior:** I cannot pan on the single bar of the plot. Also, if the HIC is calculated, will there be a different bar group as for (BRain (VIVA+ Damage))?

- [ ] **Task:** Peak head acceleration
	- **Details / expected behavior:** Why is it displayed a plot of the head acceleration but the peak head acceleration in the summary of the head is not present?
	- 
- [ ] **Task:** Neck injury criterion
	- **Details / expected behavior:** Why is it present a plot of the NIC if there is n/a on top summary? Also, values seems a bit high, and the NIC tolerance is not correct as far as I know, revise this part
  
- [ ] **Task:** Ribs fracture values
	- **Details / expected behavior:** rib part groups not found. Furthermore, remove the occupant age. The rib material charachteristics is computed from the solver through the age parameter, it is an input file and should not be changed.
  
- [ ] **Task:** Peak pelvis acceleration and thoracic spine in lower body
	- **Details / expected behavior:** Why is it displayed a plot of the pelvic acceleration but the peak pelvis acceleration in the summary of the pelvis is not present? Why is present the thoracic spine in the lower body?

- [ ] **Task:** Highest belt force
	- **Details / expected behavior:** Why is the highest belt force 4.9 kN but the peak occupant contact force is 13.4 kN? Seems a bit counter intuitive
	- 

## 2. Seatbelt Fix and Other Functions

- [ ] **Task:** Signal browser retractor retractor force in engineering details
	- **Details / expected behavior:** What type of force is this?
  
- [ ] **Task:** Belt forces and energy dissipated along the fabric
	- **Details / expected behavior:** Usually also the force at the 1D seatbelt elements attached to the anchor are displayed. See if the modeling of the belt take it in consideration
	- Display the internal energy of the fabrics, also the sums of the internal energies should work well

## 3. Airbag Implementation

- [ ] **Task:** First implementation
	- **Details / expected behavior:** At the moment, plot just the following statistics:
      - Pressure
      - Internal energy
      - volume
      - contact force with the whole occupant
