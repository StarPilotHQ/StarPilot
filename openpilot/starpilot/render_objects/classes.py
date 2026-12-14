CLASSES = ("vehicle", "person", "cyclist", "traffic_light", "stop_sign", "hydrant")
VEHICLE, PERSON, CYCLIST, TRAFFIC_LIGHT, STOP_SIGN, HYDRANT = range(len(CLASSES))
ON_GROUND = (VEHICLE, PERSON, CYCLIST)
HEADLIGHTS, TAILLIGHTS = 3, 4  # vehicle lamp values beside the traffic light colours
