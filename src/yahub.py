
import logging, argparse
import csv,re,yaml
import atexit, signal
import math,time
import asyncio

from datetime import datetime
from config import Config

from yrun import Yrun
from downsampler import Downsampler

NAME = 'yahub'
VERSION = 0.44

# the concept of topic and payload concept comes from node-red

class Msg() :
  topic = 'etc'
  payload = None
  def __init__(self, t, p, s=None):
    self.topic = t
    self.payload = p
    self.ifname = s
  def __repr__(self):
    return f'{self.topic} : {str(self.payload)}'


def unpackPayload(msg):    # into a stream of separate messages
  if type(msg.payload) is not dict:
    return(msg)
  msgs = []
  for k, v in msg.payload.items() :
    m = Msg(msg.topic, v, msg.ifname)
    m.measurement = k
    if hasattr(msg, 'label'):
      m.label = msg.label
    msgs.append(m)
  return msgs


'''
  apply default configuration to the fields used
  by influx if they haven't alreaddy been set
'''

def prepareDataForInflux(msg, hostname):
  if not hasattr(msg, 'measurement'):
    msg.measurement = 'sensor'

  if not hasattr(msg, 'fields'):
    msg.fields = msg.payload if type(msg.payload) is dict else { msg.topic : msg.payload }

  if not hasattr(msg, 'tags'):
    msg.tags = {}

  if not hasattr(msg, 'timestamp'):
    msg.timestamp = getattr(msg, 'timestamp', (math.floor(time.time()/10)) * 10 ) # round to nearest 10 secs

  if not hasattr(msg, 'time'):
    msg.time = datetime.fromtimestamp(msg.timestamp)

  msg.topic = msg.topic.replace(" ","_") if msg.topic else 'notopic'
  return msg


class TerminateTaskGroup(Exception):
    """Exception raised to terminate a task group."""


class Yahub:
  consumersOfData = []
  consumersOfControl = []
  #threads = []
  hostname = 'unknown'
  tasks = set()
  logger = None
  networkAvailable = asyncio.Event()
  networkAvailable.set()
  downsampler = Downsampler()

  def __init__(self, args):

    logfmt = '%(asctime)s %(levelname)-5s %(name)s %(message)s'
    logging.basicConfig(level=args.loglevel.upper(),format=logfmt, datefmt='%H:%M:%S')

    # create a log handler that writes to an intermediate queue
    from asyncioQueueLogHandler import AsyncioQueueLogHandler
    self.queueLogHandler = AsyncioQueueLogHandler()
    # set a format and log level
    formatter = logging.Formatter(logfmt, datefmt='%H:%M:%S')
    self.queueLogHandler.setFormatter(formatter)
    self.queueLogHandler.setLevel(logging.INFO)

    logging.getLogger('').addHandler(self.queueLogHandler)
    self.logger = logging.getLogger('yahub')
    self.configFile = args.config
    self.dropMsgsFromIface = [args.drop]

  def start(self):
    try:
      asyncio.run(self.run())
    except* TerminateTaskGroup as tge:
      self.logger.debug(f"async taskgroup terminated")
    finally:
      self.logger.info(f"async taskgroup shutdown complete")

  async def ask_exit(self, tg, signame):
    self.logger.info(f"shutdown initiated, {signame} received")
    raise TerminateTaskGroup()

  async def run(self):
    config = None
    self.logger.info(f'{NAME} version {VERSION}, loading config from {self.configFile}')
    with open(self.configFile) as yfile:
      config = Config(yaml.safe_load(yfile))

    async with asyncio.TaskGroup() as tg:
      loop = asyncio.get_event_loop()
      for signame in ('SIGINT', 'SIGTERM'):
          loop.add_signal_handler(getattr(signal, signame),
                                  lambda signame=signame: tg.create_task(self.ask_exit(tg, signame),name='SignalHandler'))
      from yrun import getIP
      host = getIP()
      self.hostname = host['hostname'] if host else 'offline'
      self.logger.info(f'{host}')

      self.yrun = Yrun(self, config, 'yrun')
      self.stask = tg.create_task(self.yrun.run(), name='yrun')

      # start cloud logger first so subsequent failures are subsequent

      if config.get('mqttCloud','enable', False):
        from mqtt import Ymqtt
        mqtt = Ymqtt(self, config,'mqttCloud')
        mqtt.subscribe(config.get('mqttCloud', 'subscribe',f'{self.hostname}/request/#'))
        self.qtask = tg.create_task(mqtt.run(), name='mqttCloud')
        self.queueLogHandler.addListener(mqtt)  #log messages to cloud
        self.ltask = tg.create_task(self.queueLogHandler.run(), name='AsyncioQueueLogHandler')

        self.consumersOfData.append(mqtt)
        self.consumersOfControl.append(mqtt)

      if config.get('mqttLocal','enable', False):
        from mqtt import Ymqtt
        mqttl = Ymqtt(self, config,'mqttLocal',)
        mqttl.subscribe(config.get('mqttLocal', 'subscribe','local/request/#'))
        self.qtask = tg.create_task(mqttl.run(), name='mqttLocal')

      if config.get('influxLocal','enable', False):
        from influx import Yinflux
        influx = Yinflux(self, config, 'influxLocal')
        self.itask = tg.create_task(influx.run(), name='influxLocal')
        self.consumersOfData.append(influx)

      if config.get('influxCloud','enable', False):
        from influx import Yinflux
        influx = Yinflux(self, config, 'influxCloud')
        self.itask = tg.create_task(influx.run(), name='influxCloud')
        self.consumersOfData.append(influx)

      if config.get('serialModbus','enable', False):
        from modbus import Ymodbus
        self.modbus = Ymodbus(self, config, 'serialModbus')
        self.mtask = tg.create_task(self.modbus.run(), name='serialModbus')

      if config.get('oneWire', 'enable', False):
        from onewire import Yonewire
        self.onewire = Yonewire(self, config,'oneWire')
        #if false and self.yonewire.enable:
        self.otask = tg.create_task(self.onewire.run(), name='oneWire')

      if config.get('pulses', 'enable', False):
        from pulses import Pulses
        self.pulses = Pulses(self, config,'pulses')
        self.otask = tg.create_task(self.pulses.run(), name='pulses')

      if config.get('nasa', 'enable', False):
        from nasa import YNasa
        self.nasa = YNasa(self, config,'nasa')
        #if false and self.yonewire.enable:
        self.ntask = tg.create_task(self.nasa.run(), name='nasa')

      # Run NiceGUI attached to the running loop
      # reload=False is required when running inside custom asyncio event loops

      if config.get('dashboard', 'enable', False):
        import uvicorn
        from fastapi import FastAPI
        from dashboard import Dashboard,init_dashboard

        self.dashboard = Dashboard(self, config,'dashboard')
        self.tdash = tg.create_task(self.dashboard.run(), name='dashboard')
        self.consumersOfData.append(self.dashboard)

        app = FastAPI()
        init_dashboard(app, self.dashboard)
        port=8080
        config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="error")
        server = uvicorn.Server(config)

        # Run the server concurrently in the main asyncio loop
        self.logger.info(f"Starting web dashboard on http://0.0.0.0:{port}")
        tg.create_task(server.serve(), name='dashboard')

      self.logger.info('startup completed')


  def route(self, msg):
    msgs = msg if type(msg) is list else [msg]
    for msg in msgs:
      #self.logger.debug(f"about to route: {msg.ifname}:{msg}")

      if msg.ifname in self.dropMsgsFromIface:
        self.logger.info(f'dropping from {msg.ifname}: {msg} ')
        continue

      # discard payload properties that have not chnaged
      msg = self.downsampler.digest(msg)
      if not msg :
        continue

      if re.match(r"^(response)", msg.topic):
        #pass   # yahub generates responses so we don't want to re=process them
        continue

      elif re.match(r"^(request/subprocess/run)", msg.topic):
        self.yrun.enqueue(msg)
        self.logger.debug(f"yrun route: {msg}")
        continue

      elif re.match(r"^(sys|log)", msg.topic):
        if msg.source == 'mqttCloud' :
          for consumer in self.consumersOfControl:
            consumer.enqueue(msg)
        continue

      elif re.match(r"^bridge", msg.topic):  #zigbee2mqtt
        #self.logger.debug(f'dropping {msg.topic}')
        continue
      # test for sensor name of the form a23, d12, s9, needs to be yaml file.

      ifname = getattr(msg, 'ifname', '')
      consumers = [x for x in self.consumersOfData if ifname != x.root]
      #names = [x.root for x in consumers]
      msg = prepareDataForInflux(msg, self.hostname)
      for consumer in consumers:
        if consumer.root in ['influxLocal', 'influxCloud'] :
          if getattr(msg, 'unpackProperties', False):
            for m1 in unpackPayload(msg):
              m1 = prepareDataForInflux(m1, self.hostname)
              self.logger.debug(f"unpacked {ifname}:{m1.topic} measurement:{m1.measurement} fields:{str(m1.fields)} tags: {str(m1.tags)}")
              self.dispatch(m1, consumer)
          else:
            self.dispatch(msg, consumer)
        else:
          self.dispatch(msg, consumer)
      continue
      #self.logger.debug(f'Dropping {msg.source}:{msg.topic}, no handler')
 
  def dispatch(self, msg, consumer):
    consumer.enqueue(msg)
    self.logger.debug(f"dispatching {msg.topic} to {consumer.root}")


if __name__ == "__main__":

  usage = "%prog <commands>"
  parser = argparse.ArgumentParser(description='Yahub - Yet Another HUB')

  parser.add_argument('-d','--drop', default='', help="Drop and print messages from interface to INFO %(default)s.")

  parser.add_argument('-l','--loglevel', default='INFO', help="Set the logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL), default is %(default)s.")

  parser.add_argument('-c','--config', default='yahub.yaml', help="Use configuration file %(default)s.")

  args = parser.parse_args()

  yahub = Yahub(args)
  yahub.start()


