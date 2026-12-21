import os
print('home contents:', os.listdir('/home'))
try:
    print('pid1 env keys:', [x.split(b'=')[0] for x in open('/proc/1/environ','rb').read().split(b'\0') if x][:10])
except Exception as e:
    print('pid1 env:', e)
