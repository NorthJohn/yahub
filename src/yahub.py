
from datetime import datetime
import logging, argparse
import re,yaml
from unittest import case
import signal
import asyncio

from config import Config
from yrun import Yrun
from downsampler import Downsampler
from yahub_types import Msg, TerminateTaskGroup

NAME = 'yahub'
VERSION = 0.45

class Yahub:
  consumersOfData = []
  consumersOfControl = []
  #threads = []
  hostname = 'unknown'
  tasks = set()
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
    self.dropMsgs = args.drop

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
  
      plugins = config.map
      for name, props in plugins.items():
        if props.get('enable', False) == False:
          continue
        pluginType = props.get('type', name)
        match(pluginType): 

          case 'mqtt':
            from mqtt import Ymqtt
            mqtt = Ymqtt(self, config, name)
            mqtt.subscribe(config.get(name, 'subscribe', 'local/request/#'))
            self.qtask = tg.create_task(mqtt.run(), name=name)
            self.queueLogHandler.addListener(mqtt)  #log messages to cloud
            self.ltask = tg.create_task(self.queueLogHandler.run(), name='AsyncioQueueLogHandler')
            self.consumersOfData.append(mqtt)
            self.consumersOfControl.append(mqtt)

          case 'influx':
            from influx import Yinflux
            influx = Yinflux(self, config, name)
            self.itask = tg.create_task(influx.run(), name=name)
            self.consumersOfData.append(influx)

          case 'oneWire':
            from onewire import Yonewire
            self.onewire = Yonewire(self, config, name)
            self.otask = tg.create_task(self.onewire.run(), name=name)

          case 'pulses':
            from pulses import Pulses
            self.pulses = Pulses(self, config, name)
            self.otask = tg.create_task(self.pulses.run(), name=name)

          case 'nasa':
            from nasa import YNasa
            self.nasa = YNasa(self, config, name)
            self.otask = tg.create_task(self.nasa.run(), name=name)

          case 'sigen':
            from sigen import SigenCloud
            self.sigen = SigenCloud(self, config, name)
            self.otask = tg.create_task(self.sigen.run(), name=name)

          case 'nicegui':
            import uvicorn
            from fastapi import FastAPI
            from dashboard import Dashboard,init_dashboard

            self.dashboard = Dashboard(self, config, name)
            self.tdash = tg.create_task(self.dashboard.run(), name=name)
            self.consumersOfData.append(self.dashboard)

            app = FastAPI()
            init_dashboard(app, self.dashboard)
            port = config.get(name, 'port', 8080)
            log_level = config.get(name, 'log_level', 'error')
            uviconfig = uvicorn.Config(app, host="0.0.0.0", port=port, log_level=log_level)
            uviserver = uvicorn.Server(uviconfig)

            # Run the server concurrently in the main asyncio loop
            self.logger.info(f"Starting web dashboard on http://0.0.0.0:{port}")
            tg.create_task(uviserver.serve(), name='uviserver')

          case _:
              self.logger.warning(f"Unknown plugin name: {name} type: {pluginType}")
        
      self.logger.info('startup completed')


  def route(self, msg, unpackProperties=False):
    msgs = msg if type(msg) is list else [msg]
    for msg in msgs:

      if self.dropMsgs and msg.ifname and msg.ifname == self.dropMsgs:
        humanTime = datetime.fromtimestamp(msg.timestamp).strftime('%H:%M:%S')
        print(f'{"retained" if getattr(msg, "retain", False) else humanTime} {msg} ')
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
      msg = Msg.prepareDataForInflux(msg, self.hostname)
      for consumer in consumers:
        tipe = consumer.config.get(consumer.root,'type', None)
        if tipe is not None and tipe == 'influx' and getattr(msg, 'measurement', None) is not None: 
          if unpackProperties:
            for m1 in msg.unpackPayload():
              m1 = Msg.prepareDataForInflux(m1, self.hostname)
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

