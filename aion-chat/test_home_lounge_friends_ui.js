const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');


const ROOT = __dirname;
const HOME_PATH = path.join(ROOT, 'static', 'home.html');
const APPS_PATH = path.join(ROOT, 'static', 'home-apps.js');
const ICON_PATH = fs.existsSync(path.join(ROOT, '..', 'public', 'home-icons-v4', 'lounge-friends.svg')) ? path.join(ROOT, '..', 'public', 'home-icons-v4', 'lounge-friends.svg') : path.join(ROOT, '..', 'public', 'funIcon_0030_好友串门.png');


test('home app grid links to lounge friends with the supplied icon', () => {
  const apps = fs.readFileSync(APPS_PATH, 'utf8');

  assert.match(
    apps,
    /\{\s*id:\s*['"]lounge-friends['"],\s*name:\s*['"]好友串门['"],\s*icon:\s*['"]\/public\/(?:funIcon_0030_好友串门\.png|home-icons-v4\/lounge-friends\.svg)['"],\s*url:\s*['"]\/lounge-friends['"][\s\S]*?\}/,
  );
  assert.match(fs.readFileSync(HOME_PATH, 'utf8'), /home-apps\.js\?v=/);
  assert.equal(fs.existsSync(ICON_PATH), true);
});
