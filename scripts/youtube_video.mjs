// What YouTube says about a video: its details, and its captions in the
// language spoken in it. The skill and the web connector both ask YouTube
// through this script only, so that they give the same answers.
//   node youtube_video.mjs details VIDEO
//   node youtube_video.mjs captions VIDEO [--start S] [--end S] [--output FILE]
// Every request it makes to YouTube is recorded in the store (see record).
import { AsyncLocalStorage } from 'node:async_hooks';
import { randomBytes } from 'node:crypto';
import { appendFileSync, mkdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const PARAGRAPH_SECONDS = 60;
const ID = /^[A-Za-z0-9_-]{11}$/;

// The 11-character ID from a YouTube link of any usual form, or a bare ID;
// null if there is none. The same rules as store.py's video_id, tested
// against the same cases (tests/video_ids.json).
export function videoId(text) {
  const trimmed = text.trim();
  if (ID.test(trimmed)) return trimmed;
  let url;
  try {
    url = new URL(trimmed.includes('//') ? trimmed : `https://${trimmed}`);
  } catch {
    return null;
  }
  const host = url.hostname.replace(/^www\./, '').replace(/^m\./, '');
  const path = url.pathname.replace(/^\/+|\/+$/g, '').split('/');
  let candidate;
  if (host === 'youtu.be') candidate = path[0];
  else if (['youtube.com', 'music.youtube.com'].includes(host) && path[0] === 'watch') candidate = url.searchParams.get('v') ?? '';
  else if (host === 'youtube.com' && ['shorts', 'live', 'embed'].includes(path[0]) && path.length > 1) candidate = path[1];
  else return null;
  return ID.test(candidate) ? candidate : null;
}

export function requireVideoId(text) {
  const id = videoId(text);
  if (id === null) throw new Error(`Not a YouTube video link or ID: ${text}`);
  return id;
}

export const watchUrl = (id) => `https://www.youtube.com/watch?v=${id}`;

// The language comes from the original audio stream. Caption order cannot give it:
// a dubbed video lists a track per language, and a Spanish song listed English first.
// The YouTube Data API's defaultAudioLanguage is worse: wrong or absent on 4 of 8 videos.
export function spokenLanguageTrack(tracks, audioFormats) {
  if (tracks.length === 0) throw new Error('This video has no captions');
  const codes = tracks.map((track) => track.language_code).join(', ');
  const language = audioFormats.find((format) => format.is_original && format.language)?.language;
  if (!language) {
    if (tracks.length === 1) return tracks[0];
    throw new Error(`YouTube does not report the spoken language; captions: ${codes}`);
  }
  const base = (code) => code.split('-')[0].toLowerCase();
  const matches = tracks.filter((track) => base(track.language_code) === base(language));
  if (matches.length === 0) throw new Error(`No captions in the spoken language ${language}; captions: ${codes}`);
  return matches.find((track) => track.kind !== 'asr') ?? matches[0];
}

const eventText = (event) => (event.segs ?? []).map((seg) => seg.utf8 ?? '').join('').replace(/\s+/g, ' ').trim();

export function formatTranscript(title, id, trackName, events) {
  const url = watchUrl(id);
  const lines = [`# ${title}`, '', `- Video: ${url}`, `- Captions: ${trackName}, unedited`, ''];
  let start = null;
  let words = [];
  const flush = () => {
    lines.push(`[${clock(start)}](${url}&t=${start}s) ${words.join(' ')}`, '');
    start = null;
    words = [];
  };
  for (const event of events) {
    const text = eventText(event);
    if (!text || event.tStartMs === undefined) continue;
    const seconds = Math.floor(event.tStartMs / 1000);
    start ??= seconds;
    words.push(text);
    if (seconds - start >= PARAGRAPH_SECONDS) flush();
  }
  if (words.length > 0) flush();
  return `${lines.join('\n').trimEnd()}\n`;
}

function clock(seconds) {
  const pad = (value) => String(value).padStart(2, '0');
  return `${pad(Math.floor(seconds / 60))}:${pad(seconds % 60)}`;
}

// Every request to YouTube is recorded, as every Gemini request is, so that
// when a reply is wrong we can see what YouTube said rather than guess. Seen
// on 2026-12-03: a reply without the video, whose status and reason were
// never read, left only guesses at why YouTube had sent it.
//
// youtube-requests.jsonl, at the top of the store beside
// gemini-requests.jsonl, gets one line per request, whatever its outcome:
// ok, incomplete (YouTube replied, but the reply fails our checks) or error
// (no usable reply). The whole reply of a request that was not ok is kept in
// youtube-replies/, and its line names the file; a reply that passed is not
// kept, since it is large and its line holds what we read from it. The store
// is ~/YouTube_store, or $YOUTUBE_STORE, as in store.py.
export function storeRoot() {
  const path = process.env.YOUTUBE_STORE || '~/YouTube_store';
  return path === '~' || path.startsWith('~/') ? join(homedir(), path.slice(1)) : path;
}

export const requestsFile = () => join(storeRoot(), 'youtube-requests.jsonl');
const repliesFolder = () => join(storeRoot(), 'youtube-replies');

// A command's requests share its ID: a UTC time and 4 random hex digits, as
// for Gemini requests. caller is who asked: claude-code or connector.
export function newRequest(command, video, caller = 'claude-code') {
  const time = new Date().toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, 'Z');
  return { id: `${time}-${randomBytes(2).toString('hex')}`, command, video, caller };
}

function isJson(text) {
  try {
    JSON.parse(text);
    return true;
  } catch {
    return false;
  }
}

// A failure to record is reported but does not fail the request: the
// captions are still right, and the warning says the record is missing.
function record(request, name, started, facts, body) {
  const entry = {
    id: request.id, time: started.toISOString(), request: name, command: request.command,
    video: request.video, caller: request.caller, seconds: Math.round((Date.now() - started) / 100) / 10, ...facts,
  };
  try {
    if (entry.outcome !== 'ok' && body !== undefined) {
      mkdirSync(repliesFolder(), { recursive: true });
      entry.reply = join(repliesFolder(), `${request.id}_${request.video}_${name}.${isJson(body) ? 'json' : 'txt'}`);
      writeFileSync(entry.reply, body, { mode: 0o600 });
    }
    mkdirSync(storeRoot(), { recursive: true });
    // One write to a file opened for appending lands whole, so Claude Code
    // and the connector writing at once do not mix lines.
    appendFileSync(requestsFile(), `${JSON.stringify(entry)}\n`, { mode: 0o600 });
  } catch (error) {
    console.error(`This request to YouTube could not be recorded in ${storeRoot()}: ${error.message}`);
  }
}

// youtubei.js parses YouTube's reply about a video and drops the text, so the
// session fetches through this, which keeps the reply to the request that is
// waiting for it (videoInfo runs it inside pending).
const pending = new AsyncLocalStorage();

async function keepingFetch(input, init) {
  const response = await fetch(input, init);
  const reply = pending.getStore();
  if (reply && new URL(input.url ?? String(input)).pathname.endsWith('/player')) {
    reply.http_status = response.status;
    reply.body = await response.clone().text();
  }
  return response;
}

let youtube;

// youtubei.js is the skill's own, pinned in package.json beside this script
// and installed there with npm ci. It is loaded only here, on the first
// request to YouTube, so the other functions work without it.
async function library() {
  try {
    return await import('youtubei.js');
  } catch (error) {
    if (error.code !== 'ERR_MODULE_NOT_FOUND') throw error;
    throw new Error(`youtubei.js is not installed for this script; run: npm ci --prefix ${dirname(fileURLToPath(import.meta.url))}`);
  }
}

// Starting a session is a request to YouTube too, made once per process.
function session(request) {
  // A session that failed to start is not kept: the connector is a
  // long-running process, and the next call should try again.
  youtube ??= library().then(async ({ Innertube }) => {
    const started = new Date();
    try {
      const created = await Innertube.create({ fetch: keepingFetch });
      record(request, 'session', started, { outcome: 'ok' });
      return created;
    } catch (error) {
      record(request, 'session', started, { outcome: 'error', error: error.message });
      throw error;
    }
  }).catch((error) => { youtube = undefined; throw error; });
  return youtube;
}

// What a reply about a video says, for its record.
function videoFacts(info) {
  const facts = {
    status: info.playability_status?.status ?? null,
    reason: info.playability_status?.reason ?? null,
    title: info.basic_info?.title ?? null,
    length: info.basic_info?.duration ?? null,
    spoken_language: (info.streaming_data?.adaptive_formats ?? []).find((format) => format.is_original && format.language)?.language ?? null,
    tracks: (info.captions?.caption_tracks ?? []).map((track) => ({
      language: track.language_code, kind: track.kind ?? 'uploaded', name: track.name?.text ?? null,
    })),
  };
  if (facts.status === 'OK' && facts.title) {
    try {
      facts.captions = trackFor(info).language_code;
    } catch (error) {
      facts.captions = `no usable captions: ${error.message}`;
    }
  }
  return facts;
}

// The first of the two requests for captions: YouTube's reply about the
// video, with its details and the list of its caption tracks, but no text.
export async function videoInfo(id, request = newRequest('info', id)) {
  const youtube = await session(request);
  const reply = {};
  const started = new Date();
  let info;
  try {
    info = await pending.run(reply, () => youtube.getBasicInfo(id, { client: 'ANDROID_VR' }));
  } catch (error) {
    record(request, 'video', started, { outcome: 'error', http_status: reply.http_status ?? null, error: error.message }, reply.body);
    throw error;
  }
  const facts = { http_status: reply.http_status ?? null, ...videoFacts(info) };
  try {
    answered(info);
  } catch (error) {
    record(request, 'video', started, { outcome: 'incomplete', ...facts, error: error.message }, reply.body);
    throw error;
  }
  record(request, 'video', started, { outcome: 'ok', ...facts });
  return info;
}

// YouTube sometimes answers without the video: no title, no length, no
// caption tracks, as when it asks the client to sign in to show it is not a
// bot. youtubei.js raises an error only for an unavailable video, so such an
// answer would read as a video without captions, and send Claude to pay
// Gemini for a transcript the captions already give. Seen on 2026-12-03:
// video_info gave "Title: undefined" and "This video has no captions" for a
// video with English captions, which a call a minute later read.
export function answered(info) {
  const status = info.playability_status?.status;
  if (status === 'OK' && info.basic_info?.title) return info;
  const reason = info.playability_status?.reason;
  throw new Error(`YouTube did not give this video's details (${status ?? 'no status'}${reason ? `: ${reason}` : ''}); `
    + 'this says nothing about its captions. Try again in a minute');
}

export function trackFor(info) {
  return spokenLanguageTrack(
    info.captions?.caption_tracks ?? [],
    info.streaming_data?.adaptive_formats ?? [],
  );
}

// The second request: the track's caption events. A track YouTube lists but
// sends without any text is an error, never a video without captions: the
// track's presence says the captions exist, so the reply, not the video, is
// at fault.
export async function captionEvents(track, request = newRequest('captions', null)) {
  const url = new URL(track.base_url);
  url.searchParams.set('fmt', 'json3');
  const facts = { track: { language: track.language_code, kind: track.kind ?? 'uploaded' } };
  const started = new Date();
  let response;
  let body;
  try {
    response = await fetch(url);
    body = await response.text();
  } catch (error) {
    record(request, 'captions', started, { outcome: 'error', ...facts, error: error.message });
    throw error;
  }
  Object.assign(facts, { http_status: response.status, bytes: Buffer.byteLength(body) });
  if (!response.ok) {
    const error = new Error(`Caption request failed with HTTP ${response.status}`);
    record(request, 'captions', started, { outcome: 'error', ...facts, error: error.message }, body);
    throw error;
  }
  let events;
  try {
    events = withText(track, body);
  } catch (error) {
    record(request, 'captions', started, { outcome: 'incomplete', ...facts, error: error.message }, body);
    throw error;
  }
  record(request, 'captions', started, { outcome: 'ok', ...facts, lines: events.filter(eventText).length });
  return events;
}

export function withText(track, body) {
  let events = [];
  try {
    events = JSON.parse(body).events ?? [];
  } catch {
    // An empty or broken reply is handled below, like one without text.
  }
  if (!events.some(eventText)) {
    throw new Error(`YouTube sent the ${track.language_code} captions without any text; `
      + 'this says nothing about whether the video has captions. Try again in a minute');
  }
  return events;
}

// Events that start in [start, end), in seconds; either end may be left open.
export function eventsInRange(events, start, end) {
  return events.filter((event) => {
    const seconds = (event.tStartMs ?? 0) / 1000;
    return (start === undefined || seconds >= start) && (end === undefined || seconds < end);
  });
}

function checkRange(start, end) {
  for (const value of [start, end]) {
    if (value !== undefined && !(Number.isFinite(value) && value >= 0)) throw new Error(`Not a time in seconds: ${value}`);
  }
  if (start !== undefined && end !== undefined && start >= end) throw new Error('Require 0 <= start < end');
}

// The video's details and which captions it has in the spoken language, as
// lines of text. When YouTube's reply lacks the video, this is an error
// (see answered); "no usable captions" is said only of a video YouTube gave.
// caller is recorded with the request.
export async function videoDetails(video, { caller } = {}) {
  const id = requireVideoId(video);
  const info = await videoInfo(id, newRequest('details', id, caller));
  let captions;
  try {
    const track = trackFor(info);
    captions = `${track.language_code} (${track.name?.text ?? 'captions'})`;
  } catch (error) {
    captions = `no usable captions: ${error.message}`;
  }
  const basic = info.basic_info;
  return [
    `Title: ${basic.title}`,
    `Channel: ${basic.author}`,
    `Length: ${basic.duration} seconds`,
    `Spoken-language captions: ${captions}`,
    `URL: ${watchUrl(id)}`,
  ].join('\n');
}

// The captions in the spoken language as timestamped paragraphs, for
// [start, end) in seconds or the whole video. caller is recorded with the
// requests.
export async function captions(video, start, end, { caller } = {}) {
  const id = requireVideoId(video);
  checkRange(start, end);
  const request = newRequest('captions', id, caller);
  const info = await videoInfo(id, request);
  const track = trackFor(info);
  const all = await captionEvents(track, request);
  const events = eventsInRange(all, start, end).filter(eventText);
  if (events.length === 0) {
    const times = all.filter(eventText).map((event) => Math.floor((event.tStartMs ?? 0) / 1000));
    throw new Error(`No captions from ${start ?? 0} to ${end ?? 'the end'} seconds; `
      + `this video's captions run from ${Math.min(...times)} to ${Math.max(...times)} seconds`);
  }
  return formatTranscript(info.basic_info.title, id, track.name?.text ?? track.language_code, events);
}

const USAGE = `Usage:
  youtube_video.mjs details VIDEO
  youtube_video.mjs captions VIDEO [--start SECONDS] [--end SECONDS] [--output FILE]
VIDEO is a YouTube link or an 11-character ID.`;

class UsageError extends Error {}

function seconds(value) {
  if (value === undefined) return undefined;
  if (!/^\d+(\.\d+)?$/.test(value)) throw new UsageError(`Not a time in seconds: ${value}`);
  return Number(value);
}

async function main(argv) {
  let parsed;
  try {
    parsed = parseArgs({
      args: argv,
      allowPositionals: true,
      options: { start: { type: 'string' }, end: { type: 'string' }, output: { type: 'string' } },
    });
  } catch (error) {
    throw new UsageError(error.message);
  }
  const { positionals: [command, video, ...extra], values } = parsed;
  if (!video || extra.length > 0) throw new UsageError('Give a command and one video');
  if (command === 'details') {
    if (Object.keys(values).length > 0) throw new UsageError('details takes no options');
    console.log(await videoDetails(video));
  } else if (command === 'captions') {
    const text = await captions(video, seconds(values.start), seconds(values.end));
    if (values.output) {
      writeFileSync(values.output, text);
      console.log(`Saved the captions to ${values.output}`);
    } else {
      process.stdout.write(text);
    }
  } else {
    throw new UsageError(`Unknown command: ${command}`);
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).catch((error) => {
    console.error(error instanceof UsageError ? `${error.message}\n${USAGE}` : error.message);
    process.exit(error instanceof UsageError ? 2 : 1);
  });
}
