// What YouTube says about a video: its details, and its captions in the
// language spoken in it. The skill and the web connector both ask YouTube
// through this script only, so that they give the same answers.
//   node youtube_video.mjs details VIDEO
//   node youtube_video.mjs captions VIDEO [--start S] [--end S]
// Every request it makes to YouTube is recorded in the store (see record),
// and its YouTube session is kept there (see session). A video's captions are
// kept in the store too, as an answer like any other (see keepCaptions).
import { AsyncLocalStorage } from 'node:async_hooks';
import { createHash, randomBytes } from 'node:crypto';
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { mkdir, readdir, readFile, rename, stat, unlink, writeFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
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

// YouTube marks a change of speaker on the segment that starts the new turn. In
// some tracks its text says so too, with >>; in others (a Hindi one with 2,059
// marks) only the mark does, so >> is added there.
const unshownChange = (seg) => Boolean(seg.isSpeakerChange) && /\S/.test(seg.utf8 ?? '') && !/^\s*>>/.test(seg.utf8);
const segmentText = (seg) => (unshownChange(seg) ? ` >> ${seg.utf8}` : seg.utf8 ?? '');
const eventText = (event) => (event.segs ?? []).map(segmentText).join('').replace(/\s+/g, ' ').trim();

export function formatTranscript(title, id, trackName, events, notes = []) {
  const url = watchUrl(id);
  const added = events.some((event) => (event.segs ?? []).some(unshownChange))
    ? ['YouTube marks changes of speaker here without showing them in its text; they are added as >>'] : [];
  const lines = [`# ${title}`, '', `- Video: ${url}`, `- Captions: ${trackName}, unedited`,
    ...[...added, ...notes].map((note) => `- ${note}`), ''];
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
      const what = entry.attempt === undefined ? name : `${name}-${entry.attempt}`;
      entry.reply = join(repliesFolder(), `${request.id}_${request.video}_${what}.${isJson(body) ? 'json' : 'txt'}`);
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

// A session is what youtubei.js gets from YouTube before it can ask about a
// video: an anonymous visitor ID with the settings that go with it, and
// YouTube's player script. Every request then carries the visitor ID. Started
// afresh in every process, as before 2026-12-03, it made this computer a
// stream of first-time visitors, each asking for a video at once: Claude Code
// starts a process per command, the connector one per restart. Both refusals
// seen that day ("Sign in to confirm you're not a bot") came on a fresh
// session. So the session is kept in the store, in youtube-session/, and
// every process, Claude Code's and the connector's alike, uses the same one:
// to YouTube, one returning visitor, which this computer is. It is not a
// sign-in; no Google account is involved. It has no age limit: it is replaced
// only when YouTube keeps refusing it (see videoInfo).
const sessionFolder = () => join(storeRoot(), 'youtube-session');
const SESSION_FILE = 'innertube_session_data'; // youtubei.js's name for it

// youtubei.js keeps YouTube's player script under its version, 8 hex digits,
// and reads only the version YouTube names as current. Each new version adds
// a file (70 KB on 2026-12-03), so when one is kept, all but the newest
// PLAYERS_KEPT are deleted. More than one is kept because YouTube can serve
// two versions in turn while it changes over, and a deleted one is
// downloaded again. Files named otherwise are never deleted here.
const PLAYER_FILE = /^[0-9a-f]{8}$/;
const PLAYERS_KEPT = 3;

// youtubei.js's cache interface, on files in sessionFolder: the session
// data, and the player script under its version. A folder that cannot be
// used leaves the session unkept, with a warning, as a record that cannot be
// written does; the requests still work.
class SessionFiles {
  #warned = false;

  get cache_dir() {
    return sessionFolder();
  }

  #path(key) {
    return join(sessionFolder(), basename(key));
  }

  #warn(error) {
    if (!this.#warned) console.error(`The YouTube session could not be kept in ${sessionFolder()}: ${error.message}`);
    this.#warned = true;
  }

  async get(key) {
    try {
      const data = await readFile(this.#path(key));
      return data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
    } catch (error) {
      if (error.code !== 'ENOENT') this.#warn(error);
      return undefined;
    }
  }

  async set(key, value) {
    try {
      await mkdir(sessionFolder(), { recursive: true, mode: 0o700 });
      // Written beside it and renamed, so that another process reading it
      // at that moment gets the old file or the new one, never half of one.
      const temporary = `${this.#path(key)}.${process.pid}.tmp`;
      await writeFile(temporary, new Uint8Array(value), { mode: 0o600 });
      await rename(temporary, this.#path(key));
      if (PLAYER_FILE.test(basename(key))) await this.#removeOldPlayers();
    } catch (error) {
      this.#warn(error);
    }
  }

  async #removeOldPlayers() {
    const players = [];
    for (const name of await readdir(sessionFolder())) {
      if (!PLAYER_FILE.test(name)) continue;
      try {
        players.push({ name, time: (await stat(join(sessionFolder(), name))).mtimeMs });
      } catch (error) {
        if (error.code !== 'ENOENT') throw error; // another process deleted it
      }
    }
    players.sort((a, b) => b.time - a.time);
    for (const { name } of players.slice(PLAYERS_KEPT)) await this.remove(name);
  }

  async remove(key) {
    try {
      await unlink(this.#path(key));
    } catch (error) {
      if (error.code !== 'ENOENT') this.#warn(error);
    }
  }
}

const sessionFiles = new SessionFiles();

// When the kept session was last written, or null if there is none. This
// tells a session read from the store from a new one, and a process when
// another has replaced the session it is using.
function keptSessionTime() {
  try {
    return statSync(join(sessionFolder(), SESSION_FILE)).mtimeMs;
  } catch {
    return null;
  }
}

// A fingerprint of the visitor ID, not the ID: enough for the records to show
// whether two requests came from the same visitor.
function visitor(youtube) {
  const id = youtube.session?.context?.client?.visitorData;
  return id ? createHash('sha256').update(id).digest('hex').slice(0, 8) : null;
}

// The session in use, and when the kept session it came from was written.
let current;

// Starting a session is a request to YouTube too, made only when this process
// has none, or another process has replaced the kept one since: the
// connector runs for days, and should use the session Claude Code renewed.
// Its record says whether the session was the kept one or a new one.
function session(request) {
  if (current?.kept !== undefined && current.kept !== keptSessionTime()) current = undefined;
  if (current) return current.youtube;
  const entry = {};
  entry.youtube = library().then(async ({ Innertube }) => {
    const before = keptSessionTime();
    const started = new Date();
    try {
      const created = await Innertube.create({ fetch: keepingFetch, cache: sessionFiles });
      entry.kept = keptSessionTime();
      const kind = before !== null && before === entry.kept ? 'kept' : 'new';
      record(request, 'session', started, { outcome: 'ok', session: kind, visitor: visitor(created) });
      return created;
    } catch (error) {
      record(request, 'session', started, { outcome: 'error', error: error.message });
      throw error;
    }
  }).catch((error) => {
    // A session that failed to start is not kept: the next call tries again.
    if (current === entry) current = undefined;
    throw error;
  });
  current = entry;
  return entry.youtube;
}

// Forgets the session, here and in the store, so that the next request starts
// a new one, with a new visitor ID.
async function renewSession() {
  await sessionFiles.remove(SESSION_FILE);
  current = undefined;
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

// YouTube's bot check: a reply without the video that asks the client to
// sign in to confirm it is not a bot. Private and age-restricted videos ask
// for a sign-in too, with their own reasons; asking again would not change
// those answers, so they are not asked again.
export function refused(info) {
  return info.playability_status?.status === 'LOGIN_REQUIRED' && /not a bot/i.test(info.playability_status?.reason ?? '');
}

// When YouTube refuses, it is asked again after a pause, twice with each
// session: twice with the session in use, then, if it refused both times,
// twice with a new one, since a new session's first request has been
// refused too (2026-12-03). Four tries at most, over about a minute. The pause
// is a guess; the records will show whether it is long enough. Tests set it
// to 0 through the environment.
const TRIES_PER_SESSION = 2;
const SESSIONS = 2;
const PAUSE_SECONDS = Number(process.env.YOUTUBE_RETRY_PAUSE_SECONDS ?? 15);

// The first of the two requests for captions: YouTube's reply about the
// video, with its details and the list of its caption tracks, but no text.
export async function videoInfo(id, request = newRequest('info', id)) {
  const tries = TRIES_PER_SESSION * SESSIONS;
  for (let attempt = 1; ; attempt += 1) {
    const youtube = await session(request);
    const reply = {};
    const started = new Date();
    let info;
    try {
      info = await pending.run(reply, () => youtube.getBasicInfo(id, { client: 'ANDROID_VR' }));
    } catch (error) {
      record(request, 'video', started, { outcome: 'error', attempt, http_status: reply.http_status ?? null, error: error.message }, reply.body);
      // youtubei.js raises "This video is unavailable" for status ERROR (a
      // removed video, or an ID of none), with YouTube's reply attached.
      if (error.info?.status === 'ERROR') throw new Error(notGiven('ERROR', error.info.reason || error.message));
      throw error;
    }
    const facts = { attempt, http_status: reply.http_status ?? null, ...videoFacts(info) };
    if (refused(info) && attempt < tries) {
      const renew = attempt % TRIES_PER_SESSION === 0;
      const next = `asking again in ${PAUSE_SECONDS} seconds${renew ? ' with a new session' : ''}`;
      record(request, 'video', started, { outcome: 'incomplete', ...facts, error: `YouTube refused: ${facts.reason}; ${next}` }, reply.body);
      console.error(`YouTube refused to give this video's details (try ${attempt} of ${tries}: ${facts.reason}); ${next}`);
      if (renew) await renewSession();
      await sleep(PAUSE_SECONDS * 1000);
      continue;
    }
    try {
      if (refused(info)) {
        throw new Error(`YouTube refused ${tries} times to give this video's details (${facts.status}: ${facts.reason}), `
          + `the last ${TRIES_PER_SESSION} times with a new session; this says nothing about its captions. Try again later`);
      }
      answered(info);
    } catch (error) {
      record(request, 'video', started, { outcome: 'incomplete', ...facts, error: error.message }, reply.body);
      throw error;
    }
    record(request, 'video', started, { outcome: 'ok', ...facts });
    return info;
  }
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
  if (unavailable(info)) throw new Error(notGiven(status, reason));
  throw new Error(`YouTube did not give this video's details (${status ?? 'no status'}${reason ? `: ${reason}` : ''}); `
    + 'this says nothing about its captions. Try again in a minute');
}

// YouTube's own answer that it will not give this video: it is private or
// age-restricted (YouTube asks for a sign-in for either), or unplayable here
// (blocked in this country, for channel members only); or, from youtubei.js,
// status ERROR (removed, or no such video). Asking again
// gets the same answer, so its error says so, and Claude stops instead of
// retrying (a claude.ai instance pointed out, 2026-12-03, that "Try again in
// a minute" sent it to retry what could never succeed). Only a reply that
// says so plainly counts. A reason that says to try again is about the
// request, not the video (YouTube also limits requests with "This content
// isn't available, try again later"), and anything else keeps the error that
// says to try again: a wrong "try again" costs one free request, a wrong
// "will not change" gives up on a video that can be read.
const notGiven = (status, reason) => `YouTube does not give this video (${status}: ${reason}). That is its answer `
  + 'about the video, not a failed request: asking again will not change it, and its captions cannot be read here';

export function unavailable(info) {
  const status = info.playability_status?.status;
  const reason = info.playability_status?.reason ?? '';
  if (!reason || /try again/i.test(reason)) return false;
  if (status === 'LOGIN_REQUIRED') return /private|confirm your age/i.test(reason);
  return status === 'UNPLAYABLE' || status === 'AGE_CHECK_REQUIRED';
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
  return (await captionReply(track, request)).events;
}

// The track's caption reply as YouTube sent it, and its events.
async function captionReply(track, request) {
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
  return { events, body };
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

// A video's captions are kept in the store, in its material folder beside
// Gemini's answers and the speech-to-text transcripts, as an answer like any
// other, so they are read from YouTube once (owner's decision, 2026-12-07: one
// policy for everything a request gives). The first request for any part of a
// video's captions keeps the whole track:
//   captions_0-ENDs_ID.md            the whole track as timestamped paragraphs
//   captions_0-ENDs_ID.md.reply.json YouTube's reply, the caption events
//   captions_0-ENDs_ID.md.record.json the track, when it was read, by whom
// ID is the request's, as in youtube-requests.jsonl. Later requests read the
// kept reply and ask YouTube nothing. "No captions" is never kept, since
// YouTube can add them later; to read a video's captions from YouTube again,
// delete the kept ones (store.py delete-answer). store.py lists, reads, copies
// and deletes them, and STORE_README.md describes them.
const CAPTIONS = /^captions_\d+-\d+s_(\d{8}T\d{6}Z-[0-9a-f]{4})\.md$/;
const RECORD = '.record.json';
const REPLY = '.reply.json';
const materialFolder = (id) => join(storeRoot(), 'video_data', `yt-${id}`, 'material');

// A file written whole or not at all: to a temporary name, then renamed.
function writeWhole(path, text) {
  const temporary = join(dirname(path), `.${basename(path)}.${process.pid}.${randomBytes(2).toString('hex')}`);
  writeFileSync(temporary, text, { mode: 0o600 });
  renameSync(temporary, path);
}

// The newest kept captions of a video: { name, record, body }, or null.
function keptCaptions(id) {
  let names;
  try {
    names = readdirSync(materialFolder(id)).filter((name) => CAPTIONS.test(name));
  } catch {
    return null;
  }
  const name = names.sort((a, b) => a.match(CAPTIONS)[1].localeCompare(b.match(CAPTIONS)[1])).at(-1);
  if (!name) return null;
  const path = join(materialFolder(id), name);
  try {
    return { name, record: JSON.parse(readFileSync(`${path}${RECORD}`, 'utf8')), body: readFileSync(`${path}${REPLY}`, 'utf8') };
  } catch (error) {
    throw new Error(`The kept captions ${name} of ${id} cannot be read (${error.message}); delete them `
      + '(store.py delete-answer, or delete_answer) to read the captions from YouTube again');
  }
}

// Keeps a video's whole caption track in the store. A failure to keep them is
// reported and does not fail the request: the captions are still right.
function keepCaptions(id, info, track, reply, request) {
  const events = reply.events.filter(eventText);
  const lastEvent = Math.max(...events.map((event) => Math.ceil(((event.tStartMs ?? 0) + (event.dDurationMs ?? 0)) / 1000)));
  const length = Number.isFinite(info.basic_info.duration) && info.basic_info.duration > 0 ? info.basic_info.duration : lastEvent;
  const name = `captions_0-${length}s_${request.id}.md`;
  const folder = materialFolder(id);
  const path = join(folder, name);
  const trackName = track.name?.text ?? track.language_code;
  const fetched = new Date().toISOString().replace(/\.\d+Z$/, 'Z');
  const record = {
    id: request.id, video: watchUrl(id), mode: 'captions', start: 0, end: length, source: 'YouTube',
    track: { language: track.language_code, kind: track.kind ?? 'uploaded', name: trackName },
    title: info.basic_info.title, caller: request.caller, fetched, answer: path, outcome: 'ok',
  };
  try {
    mkdirSync(folder, { recursive: true });
    const infoFile = join(dirname(folder), 'info.json');
    if (!existsSync(infoFile)) {
      writeWhole(infoFile, `${JSON.stringify({ id, title: info.basic_info.title, channel: info.basic_info.author,
        duration: info.basic_info.duration }, null, 2)}\n`);
    }
    // The text last: an answer counts as there once its text is.
    writeWhole(`${path}${REPLY}`, reply.body);
    writeWhole(`${path}${RECORD}`, `${JSON.stringify(record, null, 2)}\n`);
    writeWhole(path, formatTranscript(info.basic_info.title, id, trackName, events, [`Read from YouTube at ${fetched}`]));
    return name;
  } catch (error) {
    console.error(`The captions could not be kept in ${folder}: ${error.message}`);
    return null;
  }
}

// The captions in the spoken language as timestamped paragraphs, for
// [start, end) in seconds or the whole video: from the store if it keeps
// them, otherwise from YouTube, keeping them. caller is recorded with the
// requests and the kept captions.
export async function captions(video, start, end, { caller } = {}) {
  const id = requireVideoId(video);
  checkRange(start, end);
  let all;
  let title;
  let trackName;
  let note;
  const kept = keptCaptions(id);
  if (kept) {
    ({ title } = kept.record);
    trackName = kept.record.track?.name ?? kept.record.track?.language;
    all = withText({ language_code: kept.record.track?.language }, kept.body);
    note = `Kept in the store as ${kept.name}, read from YouTube at ${kept.record.fetched}`;
  } else {
    const request = newRequest('captions', id, caller);
    const info = await videoInfo(id, request);
    const track = trackFor(info);
    const reply = await captionReply(track, request);
    ({ title } = info.basic_info);
    trackName = track.name?.text ?? track.language_code;
    all = reply.events;
    const name = keepCaptions(id, info, track, reply, request);
    note = name ? `Read from YouTube now and kept in the store as ${name}` : 'Read from YouTube now; not kept';
  }
  const events = eventsInRange(all, start, end).filter(eventText);
  if (events.length === 0) {
    const times = all.filter(eventText).map((event) => Math.floor((event.tStartMs ?? 0) / 1000));
    throw new Error(`No captions from ${start ?? 0} to ${end ?? 'the end'} seconds; `
      + `this video's captions run from ${Math.min(...times)} to ${Math.max(...times)} seconds`);
  }
  return formatTranscript(title, id, trackName, events, [note]);
}

const USAGE = `Usage:
  youtube_video.mjs details VIDEO
  youtube_video.mjs captions VIDEO [--start SECONDS] [--end SECONDS]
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
      options: { start: { type: 'string' }, end: { type: 'string' } },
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
    process.stdout.write(await captions(video, seconds(values.start), seconds(values.end)));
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
