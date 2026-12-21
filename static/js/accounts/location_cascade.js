/**
 * Cascading Country -> State -> District dropdowns with automatic Country detection.
 * Works on both Library Registration (/authentication/sign_up/) and Library Settings (/authentication/settings/).
 */
(function () {
  "use strict";

  const INDIA_STATES_DISTRICTS = {
    "Andhra Pradesh": [
      "Alluri Sitharama Raju", "Anakapalli", "Anantapur", "Annamayya", "Bapatla", "Chittoor",
      "Dr. B.R. Ambedkar Konaseema", "East Godavari", "Eluru", "Guntur", "Kakinada", "Krishna",
      "Kurnool", "Nandyal", "NTR", "Palnadu", "Parvathipuram Manyam", "Prakasam",
      "Sri Potti Sriramulu Nellore", "Sri Sathya Sai", "Srikakulam", "Tirupati",
      "Visakhapatnam", "Vizianagaram", "West Godavari", "YSR Kadapa"
    ],
    "Arunachal Pradesh": [
      "Anjaw", "Changlang", "Dibang Valley", "East Kameng", "East Siang", "Kamle",
      "Kra Daadi", "Kurung Kumey", "Lepa Rada", "Lohit", "Longding", "Lower Dibang Valley",
      "Lower Siang", "Lower Subansiri", "Namsai", "Pakke Kessang", "Papum Pare",
      "Shi Yomi", "Siang", "Tawang", "Tirap", "Upper Siang", "Upper Subansiri",
      "West Kameng", "West Siang"
    ],
    "Assam": [
      "Bajali", "Baksa", "Barpeta", "Biswanath", "Bongaigaon", "Cachar", "Charaideo",
      "Chirang", "Darrang", "Dhemaji", "Dhubri", "Dibrugarh", "Dima Hasao", "Goalpara",
      "Golaghat", "Hailakandi", "Hojai", "Jorhat", "Kamrup", "Kamrup Metropolitan",
      "Karbi Anglong", "Karimganj", "Kokrajhar", "Lakhimpur", "Majuli", "Morigaon",
      "Nagaon", "Nalbari", "Sivasagar", "Sonitpur", "South Salmara-Mankachar",
      "Tamulpur", "Tinsukia", "Udalguri", "West Karbi Anglong"
    ],
    "Bihar": [
      "Araria", "Arwal", "Aurangabad", "Banka", "Begusarai", "Bhagalpur", "Bhojpur",
      "Buxar", "Darbhanga", "East Champaran", "Gaya", "Gopalganj", "Jamui", "Jehanabad",
      "Kaimur", "Katihar", "Khagaria", "Kishanganj", "Lakhisarai", "Madhepura",
      "Madhubani", "Munger", "Muzaffarpur", "Nalanda", "Nawada", "Patna", "Purnia",
      "Rohtas", "Saharsa", "Samastipur", "Saran", "Sheikhpura", "Sheohar", "Sitamarhi",
      "Siwan", "Supaul", "Vaishali", "West Champaran"
    ],
    "Chhattisgarh": [
      "Balod", "Baloda Bazar", "Balrampur", "Bastar", "Bemetara", "Bijapur", "Bilaspur",
      "Dantewada", "Dhamtari", "Durg", "Gariaband", "Gaurela-Pendra-Marwahi",
      "Janjgir-Champa", "Jashpur", "Kabirdham", "Kanker", "Khairagarh-Chhuikhadan-Gandai",
      "Kondagaon", "Korba", "Korea", "Mahasamund", "Manendragarh-Chirmiri-Bharatpur",
      "Mohla-Manpur-Ambagarh Chowki", "Mungeli", "Narayanpur", "Raigarh", "Raipur",
      "Rajnandgaon", "Sakti", "Sarangarh-Bilaigarh", "Sukma", "Surajpur", "Surguja"
    ],
    "Goa": ["North Goa", "South Goa"],
    "Gujarat": [
      "Ahmedabad", "Amreli", "Anand", "Aravalli", "Banaskantha", "Bharuch", "Bhavnagar",
      "Botad", "Chhota Udaipur", "Dahod", "Dang", "Devbhoomi Dwarka", "Gandhinagar",
      "Gir Somnath", "Jamnagar", "Junagadh", "Kheda", "Kutch", "Mahisagar", "Mehsana",
      "Morbi", "Narmada", "Navsari", "Panchmahal", "Patan", "Porbandar", "Rajkot",
      "Sabarkantha", "Surat", "Surendranagar", "Tapi", "Vadodara", "Valsad"
    ],
    "Haryana": [
      "Ambala", "Bhiwani", "Charkhi Dadri", "Faridabad", "Fatehabad", "Gurugram",
      "Hisar", "Jhajjar", "Jind", "Kaithal", "Karnal", "Kurukshetra", "Mahendragarh",
      "Nuh", "Palwal", "Panchkula", "Panipat", "Rewari", "Rohtak", "Sirsa",
      "Sonipat", "Yamunanagar"
    ],
    "Himachal Pradesh": [
      "Bilaspur", "Chamba", "Hamirpur", "Kangra", "Kinnaur", "Kullu",
      "Lahaul and Spiti", "Mandi", "Shimla", "Sirmaur", "Solan", "Una"
    ],
    "Jharkhand": [
      "Bokaro", "Chatra", "Deoghar", "Dhanbad", "Dumka", "East Singhbhum", "Garhwa",
      "Giridih", "Godda", "Gumla", "Hazaribagh", "Jamtara", "Khunti", "Koderma",
      "Latehar", "Lohardaga", "Pakur", "Palamu", "Ramgarh", "Ranchi", "Sahibganj",
      "Seraikela Kharsawan", "Simdega", "West Singhbhum"
    ],
    "Karnataka": [
      "Bagalkot", "Ballari", "Belagavi", "Bengaluru Rural", "Bengaluru Urban", "Bidar",
      "Chamarajanagar", "Chikkaballapur", "Chikkamagaluru", "Chitradurga",
      "Dakshina Kannada", "Davanagere", "Dharwad", "Gadag", "Hassan", "Haveri",
      "Kalaburagi", "Kodagu", "Kolar", "Koppal", "Mandya", "Mysuru", "Raichur",
      "Ramanagara", "Shivamogga", "Tumakuru", "Udupi", "Uttara Kannada",
      "Vijayanagara", "Vijayapura", "Yadgir"
    ],
    "Kerala": [
      "Alappuzha", "Ernakulam", "Idukki", "Kannur", "Kasaragod", "Kollam", "Kottayam",
      "Kozhikode", "Malappuram", "Palakkad", "Pathanamthitta", "Thiruvananthapuram",
      "Thrissur", "Wayanad"
    ],
    "Madhya Pradesh": [
      "Agar Malwa", "Alirajpur", "Anuppur", "Ashoknagar", "Balaghat", "Barwani",
      "Betul", "Bhind", "Bhopal", "Burhanpur", "Chhatarpur", "Chhindwara", "Damoh",
      "Datia", "Dewas", "Dhar", "Dindori", "Guna", "Gwalior", "Harda", "Hoshangabad",
      "Indore", "Jabalpur", "Jhabua", "Katni", "Khandwa", "Khargone", "Maihar",
      "Mandla", "Mandsaur", "Mauganj", "Morena", "Narmadapuram", "Narsinghpur",
      "Neemuch", "Niwari", "Pandhurna", "Panna", "Raisen", "Rajgarh", "Ratlam",
      "Rewa", "Sagar", "Satna", "Sehore", "Seoni", "Shahdol", "Shajapur", "Sheopur",
      "Shivpuri", "Sidhi", "Singrauli", "Tikamgarh", "Ujjain", "Umaria", "Vidisha"
    ],
    "Maharashtra": [
      "Ahmednagar", "Akola", "Amravati", "Aurangabad", "Beed", "Bhandara", "Buldhana",
      "Chandrapur", "Dhule", "Gadchiroli", "Gondia", "Hingoli", "Jalgaon", "Jalna",
      "Kolhapur", "Latur", "Mumbai City", "Mumbai Suburban", "Nagpur", "Nanded",
      "Nandurbar", "Nashik", "Osmanabad", "Palghar", "Parbhani", "Pune", "Raigad",
      "Ratnagiri", "Sangli", "Satara", "Sindhudurg", "Solapur", "Thane", "Wardha",
      "Washim", "Yavatmal"
    ],
    "Manipur": [
      "Bishnupur", "Chandel", "Churachandpur", "Imphal East", "Imphal West", "Jiribam",
      "Kakching", "Kamjong", "Kangpokpi", "Noney", "Pherzawl", "Senapati",
      "Tamenglong", "Tengnoupal", "Thoubal", "Ukhrul"
    ],
    "Meghalaya": [
      "East Garo Hills", "East Jaintia Hills", "East Khasi Hills",
      "Eastern West Khasi Hills", "North Garo Hills", "Ri Bhoi", "South Garo Hills",
      "South West Garo Hills", "South West Khasi Hills", "West Garo Hills",
      "West Jaintia Hills", "West Khasi Hills"
    ],
    "Mizoram": [
      "Aizawl", "Champhai", "Hnahthial", "Khawzawl", "Kolasib", "Lawngtlai",
      "Lunglei", "Mamit", "Saiha", "Saitual", "Serchhip"
    ],
    "Nagaland": [
      "Chümoukedima", "Dimapur", "Kiphire", "Kohima", "Longleng", "Mokokchung", "Mon",
      "Niuland", "Noklak", "Peren", "Phek", "Shamator", "Tseminyü", "Tuensang",
      "Wokha", "Zünheboto"
    ],
    "Odisha": [
      "Angul", "Balangir", "Balasore", "Bargarh", "Bhadrak", "Boudh", "Cuttack",
      "Deogarh", "Dhenkanal", "Gajapati", "Ganjam", "Jagatsinghpur", "Jajpur",
      "Jharsuguda", "Kalahandi", "Kandhamal", "Kendrapara", "Kendujhar", "Khordha",
      "Koraput", "Malkangiri", "Mayurbhanj", "Nabarangpur", "Nayagarh", "Nuapada",
      "Puri", "Rayagada", "Sambalpur", "Subarnapur", "Sundargarh"
    ],
    "Punjab": [
      "Amritsar", "Barnala", "Bathinda", "Faridkot", "Fatehgarh Sahib", "Fazilka",
      "Ferozepur", "Gurdaspur", "Hoshiarpur", "Jalandhar", "Kapurthala", "Ludhiana",
      "Malerkotla", "Mansa", "Moga", "Mohali", "Muktsar", "Nawanshahr", "Pathankot",
      "Patiala", "Rupnagar", "Sangrur", "Tarn Taran"
    ],
    "Rajasthan": [
      "Ajmer", "Alwar", "Anupgarh", "Balotra", "Banswara", "Baran", "Barmer",
      "Beawar", "Bharatpur", "Bhilwara", "Bikaner", "Bundi", "Chittorgarh", "Churu",
      "Dausa", "Deeg", "Dholpur", "Didwana-Kuchaman", "Dudu", "Dungarpur",
      "Gangapur City", "Hanumangarh", "Jaipur", "Jaipur Rural", "Jaisalmer", "Jalore",
      "Jhalawar", "Jhunjhunu", "Jodhpur", "Jodhpur Rural", "Karauli", "Kekri",
      "Khairthal-Tijara", "Kota", "Kotputli-Behror", "Nagaur", "Neem Ka Thana",
      "Pali", "Phalodi", "Pratapgarh", "Rajsamand", "Salumbar", "Sanchore",
      "Sawai Madhopur", "Shahpura", "Sikar", "Sirohi", "Sri Ganganagar", "Tonk",
      "Udaipur"
    ],
    "Sikkim": ["Gangtok", "Gyalshing", "Mangan", "Namchi", "Pakyong", "Soreng"],
    "Tamil Nadu": [
      "Ariyalur", "Chengalpattu", "Chennai", "Coimbatore", "Cuddalore", "Dharmapuri",
      "Dindigul", "Erode", "Kallakurichi", "Kanchipuram", "Kanyakumari", "Karur",
      "Krishnagiri", "Madurai", "Mayiladuthurai", "Nagapattinam", "Namakkal",
      "Nilgiris", "Perambalur", "Pudukkottai", "Ramanathapuram", "Ranipet", "Salem",
      "Sivaganga", "Tenkasi", "Thanjavur", "Theni", "Thoothukudi", "Tiruchirappalli",
      "Tirunelveli", "Tirupattur", "Tiruppur", "Tiruvallur", "Tiruvannamalai",
      "Tiruvarur", "Vellore", "Viluppuram", "Virudhunagar"
    ],
    "Telangana": [
      "Adilabad", "Bhadradri Kothagudem", "Hanamkonda", "Hyderabad", "Jagtial",
      "Jangaon", "Jayashankar Bhupalpally", "Jogulamba Gadwal", "Kamareddy",
      "Karimnagar", "Khammam", "Komaram Bheem", "Mahabubabad", "Mahabubnagar",
      "Mancherial", "Medak", "Medchal-Malkajgiri", "Mulugu", "Nagarkurnool",
      "Nalgonda", "Narayanpet", "Nirmal", "Nizamabad", "Peddapalli",
      "Rajanna Sircilla", "Rangareddy", "Sangareddy", "Siddipet", "Suryapet",
      "Vikarabad", "Wanaparthy", "Warangal", "Yadadri Bhuvanagiri"
    ],
    "Tripura": [
      "Dhalai", "Gomati", "Khowai", "North Tripura", "Sepahijala", "South Tripura",
      "Unakoti", "West Tripura"
    ],
    "Uttar Pradesh": [
      "Agra", "Aligarh", "Ambedkar Nagar", "Amethi", "Amroha", "Auraiya", "Ayodhya",
      "Azamgarh", "Baghpat", "Bahraich", "Ballia", "Balrampur", "Banda", "Barabanki",
      "Bareilly", "Basti", "Bhadohi", "Bijnor", "Budaun", "Bulandshahr", "Chandauli",
      "Chitrakoot", "Deoria", "Etah", "Etawah", "Farrukhabad", "Fatehpur", "Firozabad",
      "Gautam Buddha Nagar", "Ghaziabad", "Ghazipur", "Gonda", "Gorakhpur",
      "Hamirpur", "Hapur", "Hardoi", "Hathras", "Jalaun", "Jaunpur", "Jhansi",
      "Kannauj", "Kanpur Dehat", "Kanpur Nagar", "Kasganj", "Kaushambi", "Kheri",
      "Kushinagar", "Lalitpur", "Lucknow", "Maharajganj", "Mahoba", "Mainpuri",
      "Mathura", "Mau", "Meerut", "Mirzapur", "Moradabad", "Muzaffarnagar",
      "Pilibhit", "Pratapgarh", "Prayagraj", "Raebareli", "Rampur", "Saharanpur",
      "Sambhal", "Sant Kabir Nagar", "Shahjahanpur", "Shamli", "Shrawasti",
      "Siddharthnagar", "Sitapur", "Sonbhadra", "Sultanpur", "Unnao", "Varanasi"
    ],
    "Uttarakhand": [
      "Almora", "Bageshwar", "Chamoli", "Champawat", "Dehradun", "Haridwar",
      "Nainital", "Pauri Garhwal", "Pithoragarh", "Rudraprayag", "Tehri Garhwal",
      "Udham Singh Nagar", "Uttarkashi"
    ],
    "West Bengal": [
      "Alipurduar", "Bankura", "Birbhum", "Cooch Behar", "Dakshin Dinajpur",
      "Darjeeling", "Hooghly", "Howrah", "Jalpaiguri", "Jhargram", "Kalimpong",
      "Kolkata", "Malda", "Murshidabad", "Nadia", "North 24 Parganas",
      "Paschim Bardhaman", "Paschim Medinipur", "Purba Bardhaman", "Purba Medinipur",
      "Purulia", "South 24 Parganas", "Uttar Dinajpur"
    ],
    "Andaman and Nicobar Islands": ["Nicobar", "North and Middle Andaman", "South Andaman"],
    "Chandigarh": ["Chandigarh"],
    "Dadra and Nagar Haveli and Daman and Diu": ["Dadra and Nagar Haveli", "Daman", "Diu"],
    "Delhi": [
      "Central Delhi", "East Delhi", "New Delhi", "North Delhi", "North East Delhi",
      "North West Delhi", "Shahdara", "South Delhi", "South East Delhi",
      "South West Delhi", "West Delhi"
    ],
    "Jammu and Kashmir": [
      "Anantnag", "Bandipora", "Baramulla", "Budgam", "Doda", "Ganderbal", "Jammu",
      "Kathua", "Kishtwar", "Kulgam", "Kupwara", "Poonch", "Pulwama", "Rajouri",
      "Ramban", "Reasi", "Samba", "Shopian", "Srinagar", "Udhampur"
    ],
    "Ladakh": ["Kargil", "Leh"],
    "Lakshadweep": ["Lakshadweep"],
    "Puducherry": ["Karaikal", "Mahe", "Puducherry", "Yanam"]
  };

  const GLOBAL_REGIONS = {
    "India": INDIA_STATES_DISTRICTS,
    "Bangladesh": {
      "Barishal": ["Barguna", "Barishal", "Bhola", "Jhalokati", "Patuakhali", "Pirojpur"],
      "Chattogram": ["Bandarban", "Brahmanbaria", "Chandpur", "Chattogram", "Comilla", "Cox's Bazar", "Feni", "Khagrachhari", "Lakshmipur", "Noakhali", "Rangamati"],
      "Dhaka": ["Dhaka", "Faridpur", "Gazipur", "Gopalganj", "Kishoreganj", "Madaripur", "Manikganj", "Munshiganj", "Narayanganj", "Narsingdi", "Rajbari", "Shariatpur", "Tangail"],
      "Khulna": ["Bagerhat", "Chuadanga", "Jashore", "Jhenaidah", "Khulna", "Kushtia", "Magura", "Meherpur", "Narail", "Satkhira"],
      "Mymensingh": ["Jamalpur", "Mymensingh", "Netrokona", "Sherpur"],
      "Rajshahi": ["Bogura", "Joypurhat", "Naogaon", "Natore", "Chapai Nawabganj", "Pabna", "Rajshahi", "Sirajganj"],
      "Rangpur": ["Dinajpur", "Gaibandha", "Kurigram", "Lalmonirhat", "Nilphamari", "Panchagarh", "Rangpur", "Thakurgaon"],
      "Sylhet": ["Habiganj", "Moulvibazar", "Sunamganj", "Sylhet"]
    },
    "Nepal": {
      "Koshi": ["Bhojpur", "Dhankuta", "Ilam", "Jhapa", "Khotang", "Morang", "Okhaldhunga", "Panchthar", "Sankhuwasabha", "Solukhumbu", "Sunsari", "Taplejung", "Terhathum", "Udayapur"],
      "Madhesh": ["Bara", "Dhanusha", "Mahottari", "Parsa", "Rautahat", "Saptari", "Sarlahi", "Siraha"],
      "Bagmati": ["Bhaktapur", "Chitwan", "Dhading", "Dolakha", "Kathmandu", "Kavrepalanchok", "Lalitpur", "Makwanpur", "Nuwakot", "Ramechhap", "Rasuwa", "Sindhuli", "Sindhupalchok"],
      "Gandaki": ["Baglung", "Gorkha", "Kaski", "Lamjung", "Manang", "Mustang", "Myagdi", "Nawalpur", "Parbat", "Syangja", "Tanahun"],
      "Lumbini": ["Arghakhanchi", "Banke", "Bardiya", "Dang", "Eastern Rukum", "Gulmi", "Kapilvastu", "Palpa", "Parasi", "Pyuthan", "Rolpa", "Rupandehi"],
      "Karnali": ["Dailekh", "Dolpa", "Humla", "Jajarkot", "Jumla", "Kalikot", "Mugu", "Salyan", "Surkhet", "Western Rukum"],
      "Sudurpashchim": ["Achham", "Baitadi", "Bajhang", "Bajura", "Dadeldhura", "Darchula", "Doti", "Kailali", "Kanchanpur"]
    },
    "Bhutan": {
      "Western Region": ["Chukha", "Haa", "Paro", "Samtse", "Thimphu"],
      "Central Region": ["Dagana", "Gasa", "Punakha", "Tsirang", "Wangdue Phodrang"],
      "Southern Region": ["Bumthang", "Sarpang", "Trongsa", "Zhemgang"],
      "Eastern Region": ["Lhuntse", "Mongar", "Pemagatshel", "Samdrup Jongkhar", "Trashigang", "Trashiyangtse"]
    },
    "Sri Lanka": {
      "Central": ["Kandy", "Matale", "Nuwara Eliya"],
      "Eastern": ["Ampara", "Batticaloa", "Trincomalee"],
      "North Central": ["Anuradhapura", "Polonnaruwa"],
      "North Western": ["Kurunegala", "Puttalam"],
      "Northern": ["Jaffna", "Kilinochchi", "Mannar", "Mullaitivu", "Vavuniya"],
      "Sabaragamuwa": ["Kegalle", "Ratnapura"],
      "Southern": ["Galle", "Hambantota", "Matara"],
      "Uva": ["Badulla", "Monaragala"],
      "Western": ["Colombo", "Gampaha", "Kalutara"]
    },
    "United States": {
      "California": ["Alameda", "Contra Costa", "Fresno", "Los Angeles", "Orange", "Riverside", "Sacramento", "San Bernardino", "San Diego", "San Francisco", "Santa Clara"],
      "Florida": ["Broward", "Duval", "Hillsborough", "Miami-Dade", "Orange", "Palm Beach", "Pinellas"],
      "Illinois": ["Cook", "DuPage", "Kane", "Lake", "Will"],
      "New York": ["Bronx", "Erie", "Kings (Brooklyn)", "Monroe", "Nassau", "New York (Manhattan)", "Queens", "Suffolk", "Westchester"],
      "Texas": ["Bexar", "Collin", "Dallas", "Denton", "El Paso", "Fort Bend", "Harris", "Tarrant", "Travis"],
      "Washington": ["Clark", "King", "Pierce", "Snohomish", "Spokane"]
    },
    "United Kingdom": {
      "England": ["Greater London", "Greater Manchester", "West Midlands", "West Yorkshire", "Merseyside", "Kent", "Surrey", "Hampshire"],
      "Scotland": ["Edinburgh", "Glasgow", "Aberdeen", "Dundee", "Highland"],
      "Wales": ["Cardiff", "Swansea", "Newport", "Carmarthenshire"],
      "Northern Ireland": ["Belfast", "Derry", "Antrim", "Down"]
    },
    "Canada": {
      "Alberta": ["Calgary", "Edmonton", "Lethbridge", "Red Deer"],
      "British Columbia": ["Burnaby", "Kelowna", "Surrey", "Vancouver", "Victoria"],
      "Ontario": ["Brampton", "Hamilton", "Mississauga", "Ottawa", "Toronto"],
      "Quebec": ["Laval", "Montreal", "Quebec City"]
    },
    "Australia": {
      "New South Wales": ["Sydney", "Newcastle", "Wollongong"],
      "Queensland": ["Brisbane", "Gold Coast", "Sunshine Coast", "Townsville"],
      "South Australia": ["Adelaide", "Mount Gambier"],
      "Victoria": ["Melbourne", "Geelong", "Ballarat"],
      "Western Australia": ["Perth", "Bunbury"]
    },
    "United Arab Emirates": {
      "Abu Dhabi": ["Abu Dhabi", "Al Ain", "Al Dhafra"],
      "Dubai": ["Dubai"],
      "Sharjah": ["Sharjah", "Khor Fakkan"],
      "Ajman": ["Ajman"],
      "Fujairah": ["Fujairah"],
      "Ras Al Khaimah": ["Ras Al Khaimah"],
      "Umm Al Quwain": ["Umm Al Quwain"]
    },
    "Singapore": {
      "Central Region": ["Central Area", "Bishan", "Bukit Merah", "Toa Payoh"],
      "East Region": ["Bedok", "Pasir Ris", "Tampines"],
      "North Region": ["Sembawang", "Woodlands", "Yishun"],
      "North-East Region": ["Ang Mo Kio", "Hougang", "Punggol", "Sengkang"],
      "West Region": ["Bukit Batok", "Choa Chu Kang", "Clementi", "Jurong East", "Jurong West"]
    }
  };

  const FALLBACK_COUNTRIES = [
    "Afghanistan", "Albania", "Algeria", "Andorra", "Angola", "Antigua and Barbuda",
    "Argentina", "Armenia", "Australia", "Austria", "Azerbaijan", "Bahamas", "Bahrain",
    "Bangladesh", "Barbados", "Belarus", "Belgium", "Belize", "Benin", "Bhutan",
    "Bolivia", "Bosnia and Herzegovina", "Botswana", "Brazil", "Brunei", "Bulgaria",
    "Burkina Faso", "Burundi", "Cabo Verde", "Cambodia", "Cameroon", "Canada",
    "Central African Republic", "Chad", "Chile", "China", "Colombia", "Comoros",
    "Congo", "Costa Rica", "Croatia", "Cuba", "Cyprus", "Czechia", "Denmark",
    "Djibouti", "Dominica", "Dominican Republic", "Ecuador", "Egypt", "El Salvador",
    "Equatorial Guinea", "Eritrea", "Estonia", "Eswatini", "Ethiopia", "Fiji",
    "Finland", "France", "Gabon", "Gambia", "Georgia", "Germany", "Ghana", "Greece",
    "Grenada", "Guatemala", "Guinea", "Guinea-Bissau", "Guyana", "Haiti", "Honduras",
    "Hungary", "Iceland", "India", "Indonesia", "Iran", "Iraq", "Ireland", "Israel",
    "Italy", "Jamaica", "Japan", "Jordan", "Kazakhstan", "Kenya", "Kiribati", "Kuwait",
    "Kyrgyzstan", "Laos", "Latvia", "Lebanon", "Lesotho", "Liberia", "Libya",
    "Liechtenstein", "Lithuania", "Luxembourg", "Madagascar", "Malawi", "Malaysia",
    "Maldives", "Mali", "Malta", "Marshall Islands", "Mauritania", "Mauritius",
    "Mexico", "Micronesia", "Moldova", "Monaco", "Mongolia", "Montenegro", "Morocco",
    "Mozambique", "Myanmar", "Namibia", "Nauru", "Nepal", "Netherlands", "New Zealand",
    "Nicaragua", "Niger", "Nigeria", "North Korea", "North Macedonia", "Norway",
    "Oman", "Pakistan", "Palau", "Palestine", "Panama", "Papua New Guinea", "Paraguay",
    "Peru", "Philippines", "Poland", "Portugal", "Qatar", "Romania", "Russia",
    "Rwanda", "Saint Kitts and Nevis", "Saint Lucia", "Saint Vincent and the Grenadines",
    "Samoa", "San Marino", "Sao Tome and Principe", "Saudi Arabia", "Senegal",
    "Serbia", "Seychelles", "Sierra Leone", "Singapore", "Slovakia", "Slovenia",
    "Solomon Islands", "Somalia", "South Africa", "South Korea", "South Sudan",
    "Spain", "Sri Lanka", "Sudan", "Suriname", "Sweden", "Switzerland", "Syria",
    "Taiwan", "Tajikistan", "Tanzania", "Thailand", "Timor-Leste", "Togo", "Tonga",
    "Trinidad and Tobago", "Tunisia", "Turkey", "Turkmenistan", "Tuvalu", "Uganda",
    "Ukraine", "United Arab Emirates", "United Kingdom", "United States", "Uruguay",
    "Uzbekistan", "Vanuatu", "Vatican City", "Venezuela", "Vietnam", "Yemen",
    "Zambia", "Zimbabwe"
  ];

  function buildCountryList() {
    const names = new Set(FALLBACK_COUNTRIES);
    try {
      if (typeof Intl !== "undefined" && Intl.DisplayNames && Intl.supportedValuesOf) {
        const dn = new Intl.DisplayNames(["en"], { type: "region" });
        // Standard ISO two-letter country list is also covered cleanly via FALLBACK_COUNTRIES
        void dn;
      }
    } catch (_) {}
    const list = Array.from(names).sort((a, b) => a.localeCompare(b));
    return list;
  }

  function detectDefaultCountry(countryList) {
    try {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
      const tzMap = {
        "Asia/Kolkata": "India",
        "Asia/Calcutta": "India",
        "Asia/Dhaka": "Bangladesh",
        "Asia/Kathmandu": "Nepal",
        "Asia/Thimphu": "Bhutan",
        "Asia/Colombo": "Sri Lanka",
        "Asia/Dubai": "United Arab Emirates",
        "Asia/Singapore": "Singapore",
        "Europe/London": "United Kingdom",
        "America/Toronto": "Canada",
        "America/Vancouver": "Canada",
        "America/Montreal": "Canada",
        "America/New_York": "United States",
        "America/Chicago": "United States",
        "America/Denver": "United States",
        "America/Los_Angeles": "United States",
        "Australia/Sydney": "Australia",
        "Australia/Melbourne": "Australia",
        "Australia/Perth": "Australia"
      };
      if (tzMap[tz]) return tzMap[tz];

      const lang = (navigator.language || "").split("-")[1];
      if (lang && typeof Intl !== "undefined" && Intl.DisplayNames) {
        const regionName = new Intl.DisplayNames(["en"], { type: "region" }).of(lang.toUpperCase());
        if (regionName && countryList.includes(regionName)) {
          return regionName;
        }
      }
    } catch (_) {}
    return "India";
  }

  function fillSelect(selectEl, items, placeholder, selectedValue, allowOther) {
    if (!selectEl) return;
    selectEl.innerHTML = "";
    const phOpt = document.createElement("option");
    phOpt.value = "";
    phOpt.textContent = placeholder;
    phOpt.disabled = true;
    selectEl.appendChild(phOpt);

    let matched = false;
    items.forEach(item => {
      const opt = document.createElement("option");
      opt.value = item;
      opt.textContent = item;
      if (selectedValue && item.toLowerCase() === selectedValue.toLowerCase()) {
        opt.selected = true;
        matched = true;
      }
      selectEl.appendChild(opt);
    });

    if (selectedValue && !matched) {
      const savedOpt = document.createElement("option");
      savedOpt.value = selectedValue;
      savedOpt.textContent = selectedValue;
      savedOpt.selected = true;
      selectEl.appendChild(savedOpt);
      matched = true;
    }

    if (allowOther) {
      const otherOpt = document.createElement("option");
      otherOpt.value = "__other__";
      otherOpt.textContent = "Other (Enter manually)…";
      selectEl.appendChild(otherOpt);
    }

    if (!matched) {
      phOpt.selected = true;
    }
  }

  function setupLocationCascade() {
    const countryEl = document.getElementById("country");
    const stateEl   = document.getElementById("state");
    const districtEl = document.getElementById("district");
    if (!countryEl || !stateEl || !districtEl) return;
    if (countryEl.tagName !== "SELECT" || stateEl.tagName !== "SELECT" || districtEl.tagName !== "SELECT") return;

    const countries = buildCountryList();
    const initialCountry  = (countryEl.dataset.initial || "").trim();
    const initialState    = (stateEl.dataset.initial || "").trim();
    const initialDistrict = (districtEl.dataset.initial || "").trim();

    const activeCountry = initialCountry || detectDefaultCountry(countries);
    fillSelect(countryEl, countries, "Select Country", activeCountry, false);

    function promptCustomOption(selectEl, label) {
      const val = window.prompt(`Enter ${label} name:`);
      const trimmed = (val || "").trim();
      if (!trimmed) {
        selectEl.value = "";
        return "";
      }
      const existing = Array.from(selectEl.options).find(o => o.value.toLowerCase() === trimmed.toLowerCase());
      if (existing) {
        existing.selected = true;
        return existing.value;
      }
      const customOpt = document.createElement("option");
      customOpt.value = trimmed;
      customOpt.textContent = trimmed;
      customOpt.selected = true;
      const otherOpt = Array.from(selectEl.options).find(o => o.value === "__other__");
      if (otherOpt) {
        selectEl.insertBefore(customOpt, otherOpt);
      } else {
        selectEl.appendChild(customOpt);
      }
      return trimmed;
    }

    function updateStates(preselectState, preselectDistrict) {
      const c = countryEl.value;
      const stateMap = GLOBAL_REGIONS[c] || {};
      const stateNames = Object.keys(stateMap).sort((a, b) => a.localeCompare(b));
      fillSelect(
        stateEl,
        stateNames,
        stateNames.length ? `Select State / Region (${c})` : `Select or enter State (${c})`,
        preselectState || "",
        true
      );
      updateDistricts(preselectDistrict || "");
    }

    function updateDistricts(preselectDistrict) {
      const c = countryEl.value;
      const s = stateEl.value;
      const stateMap = GLOBAL_REGIONS[c] || {};
      const districts = (stateMap[s] ? [...stateMap[s]] : []).sort((a, b) => a.localeCompare(b));
      fillSelect(
        districtEl,
        districts,
        districts.length ? `Select District (${s})` : "Select or enter District",
        preselectDistrict || "",
        true
      );
    }

    countryEl.addEventListener("change", () => {
      updateStates("", "");
      stateEl.dispatchEvent(new Event("change"));
    });

    stateEl.addEventListener("change", () => {
      if (stateEl.value === "__other__") {
        promptCustomOption(stateEl, "State / Province");
      }
      updateDistricts("");
      districtEl.dispatchEvent(new Event("change"));
    });

    districtEl.addEventListener("change", () => {
      if (districtEl.value === "__other__") {
        promptCustomOption(districtEl, "District");
      }
    });

    updateStates(initialState, initialDistrict);
  }

  document.addEventListener("DOMContentLoaded", setupLocationCascade);
})();
