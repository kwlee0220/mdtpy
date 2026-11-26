
import mdtpy

# MDT instance 선택.
manager = mdtpy.connect(url="http://localhost:12985/instance-manager")
param = manager.instances['Material-T3']

param = param.parameters['name']
value = param.read_value().to_raw_object()
print(value)