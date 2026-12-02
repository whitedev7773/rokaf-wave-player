'use strict';

const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync(process.argv[2], 'utf8');
const score = fs.readFileSync(0, 'utf8');
const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)]
  .map((match) => match[1]);
const makerIndex = scripts.findIndex((script) => /MusicMaker\.createMusic\s*=/.test(script));
if (makerIndex < 0) {
  throw new Error('The supplied HTML does not expose the expected ROKAF Wave Player parser.');
}

// The player initializes Sound.context when its scripts load. The schedule
// callback lets the parser report notes without allocating Web Audio buffers.
const context = vm.createContext({ AudioContext: class {}, score, events: [] });
const options = { timeout: 30000, filename: 'wave-player-schedule.js' };
for (const script of scripts.slice(0, makerIndex + 1)) {
  vm.runInContext(script, context, options);
}
vm.runInContext(`
  Sound.fromPcm = () => null;
  MusicMaker.createMusic(score, null, (seq, gain, volume, speed, bpmFlag, bpm, start, pitch, span) => {
    (events[seq] ||= []).push([pitch, start, start + span, gain * volume]);
  });
`, context, options);
process.stdout.write(JSON.stringify(context.events));
