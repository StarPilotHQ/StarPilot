export const ONROAD_LAYOUT_TEMPLATE = `
    <section class="gx-settings gx-layout" aria-label="Colors and layout" :aria-busy="busy || undefined" :class="{'is-shrunk': state.shrunk}">
      <div class="gx-settings__header gx-page-header"><div><h1>{{ projection ? 'StarPort Layout' : 'Colors & Layout' }}</h1></div>
        <div class="gx-actions"><WikiHelp /><button class="gx-icon-btn gx-layout__info" type="button" :aria-expanded="state.aboutOpen" aria-controls="gx-layout-about" aria-label="About this editor" title="About this editor" @click="state.aboutOpen = !state.aboutOpen"><i class="bi bi-info-circle" aria-hidden="true"></i></button></div>
      </div>
      <GxNotice v-if="mode === 'local' && state.data && !state.data.editable && !(projection && state.data.reason)" tone="warn">Park the vehicle and reload to edit. If it stays unavailable, reload saved settings.</GxNotice>
      <div class="gx-layout__targets">
        <nav class="gx-layout__tabs gx-layout__segment gx-segmented" aria-label="Layout target">
          <button class="gx-btn gx-btn--tonal" :aria-pressed="!projection" :disabled="!!state.drag" @click="$emit('target', 'device')">Comma</button>
          <button class="gx-btn gx-btn--tonal" :aria-pressed="projection" :disabled="!!state.drag" @click="$emit('target', 'projection')">StarPort</button>
        </nav>
        <div v-if="mode === 'local' && state.data && state.draft && !projection && availableProfiles.length" class="gx-layout__tabs gx-layout__segment gx-segmented" role="group" aria-label="Layout size">
          <button v-for="tab in [{id:'large',label:'Big'}, {id:'compact',label:'Small'}].filter(tab => availableProfiles.includes(tab.id))" :key="tab.id" class="gx-btn gx-btn--tonal" type="button"
            :aria-pressed="state.profile === tab.id" :disabled="!!state.drag" @click="selectProfile(tab.id)">{{ tab.label }}<span v-if="state.data.activeProfile === tab.id" class="gx-layout__active" title="Active UI on the comma"><span class="gx-sr-only"> (active UI)</span></span></button>
        </div>
      </div>
      <GxCollapse><div v-show="state.aboutOpen" id="gx-layout-about" class="gx-layout__about">
        <p v-if="!projection" class="gx-note">Choose a widget to move it or change its colors. Edit the layout available on this comma.</p><p v-else class="gx-note">Move widgets for the last connected StarPort screen. The comma layout stays separate. Colors follow the comma theme. Changes apply on the next connection.</p>
        <p v-if="projection && state.data?.screen" class="gx-note">Last usable screen: {{ state.data.screen.width - state.data.screen.margin_width }} × {{ state.data.screen.height - state.data.screen.margin_height }} pixels.</p>
      </div></GxCollapse>
      <p v-if="projection && state.data?.reason" class="gx-note">{{ state.data.reason }}</p>
      <GxState v-if="mode !== 'local'">Connect to local Galaxy to edit this device’s colors and layouts.</GxState>
      <template v-else>
        <div ref="leaveBar" class="gx-layout__savebar" :class="{'gx-layout__savebar--leave': inlineLeavePrompt, 'is-stuck': state.stuck.leaveBar}" :inert="busy">
          <div v-if="snapInBar && !inlineLeavePrompt" class="gx-layout__savebar-snap" aria-hidden="true"><i class="bi bi-magnet" aria-hidden="true"></i>{{ snapSummary }}</div>
          <span role="status" :class="{'is-dirty': dirty && !inlineLeavePrompt && state.status !== 'saving'}">{{ inlineLeavePrompt ? (pendingLeave ? 'Leave without saving your changes?' : 'Discard your edits and reload the saved colors and layouts?') : state.status === 'saving' ? 'Saving…' : state.status === 'loading' ? 'Loading…' : !state.data ? 'No saved layout loaded' : state.notice || (dirty ? 'Unsaved' : 'Saved') }}</span>
          <template v-if="inlineLeavePrompt">
            <button class="gx-btn gx-btn--tonal" type="button" aria-label="Keep editing" title="Keep editing" @click="cancelLeave"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12a8 8 0 1 0 3-6M4 4v6h6"/></svg><span class="gx-layout__action-label">Keep editing</span></button>
            <button class="gx-btn gx-btn--danger" type="button" :aria-label="pendingLeave ? 'Discard and leave' : 'Discard and reload'" :title="pendingLeave ? 'Discard and leave' : 'Discard and reload'" @click="leave(state.discard)"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13"/></svg><span class="gx-layout__action-label">{{ pendingLeave ? 'Discard and leave' : 'Discard and reload' }}</span></button>
            <button v-if="pendingLeave" class="gx-btn" type="button" :disabled="!saveAvailable" aria-label="Save changes" title="Save changes" @click="saveAndLeave"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 3h12l4 4v14H3V3h2Zm2 0v6h10V3M7 21v-8h10v8"/></svg><span class="gx-layout__action-label">{{ state.status === 'saving' ? 'Saving…' : 'Save changes' }}</span></button>
          </template>
          <template v-else>
            <button class="gx-btn gx-btn--tonal" type="button" :disabled="!editAvailable || !canUndo || !!state.drag || !!state.layerDrag" aria-label="Undo" title="Undo" @click="undo"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5 4 10l5 5M4 10h10a6 6 0 0 1 0 12"/></svg><span class="gx-layout__action-label">Undo</span></button>
            <button class="gx-btn gx-btn--tonal" type="button" :disabled="!editAvailable || !canRedo || !!state.drag || !!state.layerDrag" aria-label="Redo" title="Redo" @click="redo"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 5 5 5-5 5m5-5H10a6 6 0 0 0 0 12"/></svg><span class="gx-layout__action-label">Redo</span></button>
            <div ref="moreMenu" class="gx-layout__more" @keydown.esc="closeFloating('moreOpen')">
              <button class="gx-btn gx-btn--tonal" type="button" :aria-expanded="state.moreOpen" aria-haspopup="menu" aria-label="More actions" title="More actions" @click="toggleFloating('moreOpen', 'moreMenu')"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg><span class="gx-layout__action-label">More</span></button>
              <template v-if="state.moreOpen">
                <div class="gx-layout__menu gx-popover" role="menu" aria-label="More actions">
                  <button class="gx-layout__menu-item" type="button" role="menuitem" :disabled="!!state.drag || !!state.layerDrag" @click="closeFloating('moreOpen'); requestLeave('reload')"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 7v5h-5M20 12a8 8 0 1 0-2 5"/></svg>Reload saved</button>
                  <button class="gx-layout__menu-item" type="button" role="menuitem" :disabled="!editAvailable || !stockChanged || !!state.drag || !!state.layerDrag" @click="closeFloating('moreOpen'); resetToStock()"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 11 9-8 9 8M5 10v11h14V10M9 21v-7h6v7"/></svg>Reset to stock StarPilot</button>
                  <button class="gx-layout__menu-item" type="button" role="menuitem" :disabled="!state.draft || !!state.drag || !!state.layerDrag" @click="closeFloating('moreOpen'); exportLayoutFile()"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v12m-5-5 5 5 5-5M4 21h16"/></svg>Export layout</button>
                  <button class="gx-layout__menu-item" type="button" role="menuitem" :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @click="closeFloating('moreOpen'); $refs.layoutFile.click()"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 15V3m-5 5 5-5 5 5M4 21h16"/></svg>Import layout</button>
                </div>
              </template>
            </div>
            <button class="gx-btn gx-layout__save" type="button" :disabled="!editAvailable || !dirty || !!state.drag || !!state.layerDrag" aria-label="Save changes" title="Save changes" @click="save"><svg class="gx-layout__action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 3h12l4 4v14H3V3h2Zm2 0v6h10V3M7 21v-8h10v8"/></svg><span class="gx-layout__action-label gx-layout__save-label">Save<span class="gx-layout__long"> changes</span></span></button>
          </template>
        </div>
        <input ref="layoutFile" type="file" accept=".json,application/json" class="gx-sr-only" tabindex="-1" aria-label="Choose layout file" @change="importLayoutFile">
        <GxNotice tone="danger" v-if="state.error">{{ state.error }}</GxNotice>
        <GxNotice tone="danger" v-if="state.fileError">{{ state.fileError }}</GxNotice>
        <GxNotice tone="warn" v-if="state.fileWarning">{{ state.fileWarning }}</GxNotice>
        <template v-if="state.data && state.draft">
          <p v-if="!state.data.valid" class="gx-note" role="status">{{ projection ? 'Default StarPort positions are shown. Save to keep your separate layout.' : 'The saved customization is invalid. Default colors and positions are shown; save your edits to replace it.' }}</p>
          <GalaxySettingRow feedback="draft" v-if="!projection" :row="switchRow('Auto hide the widget bar', state.draft.autoHideWidgetBar !== false)" :index="0"
            :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetBarAutoHide(value === 'On')" />
          <GalaxySettingRow feedback="draft" v-if="!projection && state.profile === 'large'" :row="switchRow('Reduce Quick Select motion', state.draft.reduceMotion === true)" :index="0"
            :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setBigDisplayPreference('reduceMotion', value === 'On')" />
          <GalaxySettingRow feedback="draft" v-if="!projection && state.profile === 'large'" :row="switchRow('Center speed display', state.draft.centerSpeedDisplay === true)" :index="0"
            :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setBigDisplayPreference('centerSpeedDisplay', value === 'On')" />
          <p v-if="quickSelectBlocked" class="gx-note" role="status">Quick Select needs space. Move a speed widget clear of either shelf area. Show tap areas to see them.</p>
          <div class="gx-layout__workspace" :inert="busy">
            <section ref="pinned" class="gx-card gx-layout__preview-card" :class="{'is-stuck': state.stuck.pinned}" aria-label="Driving screen preview" :style="{'--layout-ratio': profile.width / profile.height}">
              <div class="gx-layout__subhead"><strong>{{ layoutName }}</strong><span>{{ state.layerDrag ? "Adjusting " + selectedWidget.label : state.art.status === 'updating' || state.backdrop.status === 'updating' ? 'Updating preview…' : profile.width + " × " + profile.height }}</span></div>
              <div class="gx-layout__preview-bar">
                <GalaxySelect class="gx-field gx-field--full" aria-label="Preview scene" :value="state.scene" :disabled="!!state.drag || !!state.layerDrag" @change="state.scene = $event.target.value">
                  <optgroup v-for="group in sceneGroups" :key="group.label" :label="group.label">
                    <option v-for="scene in group.scenes" :key="scene.id" :value="scene.id" :data-collapsed-label="scene.shortLabel || scene.label">{{ scene.label }}</option>
                  </optgroup>
                  <template #note>Scenarios only preview your one <strong>{{ layoutName }}</strong>. They aren't separate layouts.</template>
                </GalaxySelect>
                <button class="gx-icon-btn gx-layout__bar-toggle" type="button" :aria-pressed="state.snapEnabled" :disabled="!!state.drag || !!state.layerDrag" aria-label="Snap to edges and centers" title="Snap to edges and centers" @click="toggleSnap"><i class="bi bi-magnet" aria-hidden="true"></i></button>
                <button class="gx-icon-btn gx-layout__bar-toggle" type="button" :aria-pressed="state.showEditingAids" aria-label="Show editing aids" title="Show editing aids" @click="toggleEditingAids"><i class="bi bi-bounding-box" aria-hidden="true"></i></button>
                <button v-if="!projection && profile.inputZones?.length" class="gx-icon-btn gx-layout__bar-toggle" type="button" :aria-pressed="state.showFavoriteZones" aria-label="Show Favorite tap areas" title="Show Favorite tap areas" @click="state.showFavoriteZones = !state.showFavoriteZones"><i class="bi bi-grid-3x3-gap" aria-hidden="true"></i></button>
                <button class="gx-icon-btn gx-layout__bar-toggle" type="button" :aria-expanded="state.tipsOpen" aria-controls="gx-layout-tips" aria-label="Preview tips and display behavior" title="Preview tips and display behavior" @click="state.tipsOpen = !state.tipsOpen"><i class="bi bi-question-circle" aria-hidden="true"></i></button>
              </div>
              <div class="gx-layout__stage">
              <span v-if="previewDenied" class="gx-layout__stage-chip gx-layout__stage-chip--bottom gx-pill" role="status">Shift into Park to see the comma screen preview.</span>
              <template v-else>
                <span v-if="state.backdrop.status === 'unavailable'" class="gx-layout__stage-chip gx-layout__stage-chip--bottom gx-pill" role="status">{{ nativeBackdropReady ? 'The comma screen could not refresh. Showing the last one.' : 'The comma screen is unavailable. Showing a sketch.' }}</span>
                <span v-if="state.art.status === 'unavailable'" class="gx-layout__stage-chip gx-layout__stage-chip--bottom gx-pill" :class="{'gx-layout__stage-chip--second': state.backdrop.status === 'unavailable'}" role="status">{{ state.art.url ? 'Widget preview could not refresh. Showing the last preview.' : 'Widget preview unavailable. Placement controls remain available.' }}</span>
              </template>
              <span v-if="state.showEditingAids && state.snapGuides.length && !snapInBar" class="gx-layout__stage-chip gx-layout__stage-chip--start gx-pill" :class="{'gx-layout__stage-chip--with-tap-areas': !projection && state.showFavoriteZones && state.profile !== 'compact'}" aria-hidden="true">{{ snapSummary }}</span>
              <span v-if="!projection && state.showFavoriteZones && state.showEditingAids && state.profile !== 'compact'" class="gx-layout__stage-chip gx-pill" aria-hidden="true"><i class="bi bi-grid-3x3-gap"></i>Tap areas</span>
              <svg ref="preview" class="gx-layout__preview" :style="{border: projection ? undefined : 'none', '--layout-glow': state.profile === 'compact' ? '4px' : '14px'}" :viewBox="'0 0 ' + profile.width + ' ' + profile.height" :width="profile.width" :height="profile.height"
                @pointerdown="previewPointerDown" @pointermove="moveDrag" @pointerup="endDrag" @pointercancel="cancelDrag" @lostpointercapture="cancelDrag"
                role="group" :aria-label="layoutName + ' preview'">
                <g id="gx-layout-stage">
                <image v-if="nativeBackdropReady" :href="layers.backdrop.url" :width="profile.width" :height="profile.height" preserveAspectRatio="none" data-preview-source="device-backdrop" />
                <template v-else>
                <defs v-if="!projection"><clipPath id="gx-road-corners">
                  <rect :width="borderFrame.width" :height="borderFrame.height" :rx="borderFrame.radius" />
                  <rect :x="borderFrame.width" :width="profile.width - borderFrame.width" :height="profile.height" />
                </clipPath></defs>
                <rect v-if="!projection" width="100%" height="100%" fill="black" />
                <g :clip-path="projection ? undefined : 'url(#gx-road-corners)'">
                <rect width="100%" height="100%" :fill="state.profile === 'compact' ? '#000' : '#252b32'" />
                <polygon :points="roadPoints([[0,1],[.4,.45],[.55,.45],[.83,1]])" fill="#303943" />
                <defs><linearGradient id="layout-road-gradient" gradientUnits="userSpaceOnUse" x1="0" :y1="profile.bounds.y" x2="0" :y2="profile.bounds.y + profile.bounds.height">
                  <stop v-for="stop in (state.profile === 'compact' && roadMode === 'color' ? [...roadGradient].reverse() : roadGradient)" :key="stop.offset" :offset="stop.offset" :stop-color="stop.color" :stop-opacity="stop.alpha" />
                </linearGradient></defs>
                <defs><linearGradient id="layout-edge-gradient" gradientUnits="userSpaceOnUse" x1="0" :y1="profile.bounds.y" x2="0" :y2="profile.bounds.y + profile.bounds.height">
                  <stop offset="0" :stop-color="roadColors.pathEdge.slice(0,7)" stop-opacity="0" />
                  <stop offset=".5" :stop-color="roadColors.pathEdge.slice(0,7)" :stop-opacity="Math.floor(alpha(roadColors.pathEdge) * .35) / 255" />
                  <stop offset="1" :stop-color="roadColors.pathEdge.slice(0,7)" :stop-opacity="Math.floor(alpha(roadColors.pathEdge) * .4) / 255" />
                </linearGradient></defs>
                <polygon v-if="state.profile === 'large' && roadStyle.pathEdge" v-for="strip in [[[.18,1],[.44,.45],[.447,.45],[.231,1]], [[.639,1],[.503,.45],[.51,.45],[.69,1]]]"
                  :points="roadPoints(strip)" fill="url(#layout-edge-gradient)" />
                <polygon :points="roadPoints(state.profile === 'large' && roadStyle.pathEdge ? [[.231,1],[.447,.45],[.503,.45],[.639,1]] : [[.18,1],[.44,.45],[.51,.45],[.69,1]])" fill="url(#layout-road-gradient)" />
                <path v-for="(line,index) in [[[.16,1],[.43,.45]],[[.71,1],[.52,.45]],[[.02,1],[.38,.45]],[[.85,1],[.57,.45]]]" :key="'road-line-'+index"
                  :d="'M'+roadPoints(line).replace(' ', ' L')"
                  :stroke="state.profile === 'compact' && index < 2 ? (roadStyle.pathEdge || '#00ff40ff') : roadColors.laneLines"
                  opacity=".7" :stroke-width="state.profile === 'compact' ? 1 : 5" />
                <image v-if="state.profile === 'compact'" href="./assets/onroad_fade.png" width="536" height="240" preserveAspectRatio="none" />
                <rect v-if="!projection && !expandedRoad && state.profile === 'large'" x="1860" y="0" width="300" :height="profile.height" fill="#090c10" />
                <g v-if="!projection && state.profile === 'large' && !expandedRoad" aria-hidden="true" pointer-events="none">
                  <g v-for="(sample, index) in [{label:'ACCEL',value:'1.08 ft/s²',accent:'#ffffff'}, {label:'STEER DELAY',value:'0.15000',accent:'#3b82f6'}, {label:'FRICTION',value:'0.12000',accent:'#22c55e'}, {label:'LAT ACCEL',value:'2.50000',accent:'#3b82f6'}, {label:'LATERAL %',value:'78.00%',accent:'#ffffff'}, {label:'TORQUE %',value:'42%',accent:'#ffffff'}, {label:'CHESTNUT',value:'',accent:'#ffffff'}]" :key="sample.label" :transform="'translate(1873 ' + (24 + index * 150) + ')'">
                    <rect width="275" height="126" rx="16" fill="#000000" stroke="#ffffff55" stroke-width="2" />
                    <rect x="253" y="4" width="18" height="118" rx="4" :fill="sample.accent" />
                    <text x="137" :y="sample.value ? 51 : 75" text-anchor="middle" :font-size="sample.label === 'STEER DELAY' ? 26 : 30" font-weight="600" fill="#ffffff">{{ sample.label }}</text>
                    <text v-if="sample.value" x="137" y="91" text-anchor="middle" font-size="30" font-weight="600" fill="#ffffff">{{ sample.value }}</text>
                  </g>
                </g>
                </g>
                </template>
                <defs v-if="!nativeBackdropReady && fallbackBorderStops"><linearGradient id="gx-fallback-border" x2="100%" y2="100%">
                  <stop v-for="(color, index) in fallbackBorderStops" :key="color" :offset="index / 3" :stop-color="color" />
                </linearGradient></defs>
                <rect v-if="!nativeBackdropReady" data-preview-source="scene-border"
                  :x="projection ? profile.bounds.x : borderInset" :y="projection ? profile.bounds.y : borderInset"
                  :width="projection ? roadBounds.width : borderFrame.width - borderStroke"
                  :height="projection ? profile.bounds.height : profile.height - 2 * borderInset"
                  :rx="projection ? 61 : borderFrame.radius - borderInset" fill="none" :stroke="fallbackBorderStops ? 'url(#gx-fallback-border)' : sceneBorder" :stroke-width="borderStroke" />
                <rect v-if="!projection" class="gx-layout__widget" role="button" tabindex="0" style="cursor: pointer"
                  :class="{'is-editing': state.inspectorPanel === 'border'}" aria-label="Edit Screen Border"
                  :aria-pressed="state.inspectorPanel === 'border'" :x="borderInset" :y="borderInset"
                  :width="borderFrame.width - borderStroke"
                  :height="profile.height - 2 * borderInset" :rx="projection ? 61 : borderFrame.radius - borderInset"
                  fill="none" stroke="transparent" :stroke-width="state.profile === 'compact' ? 16 : 48"
                  @pointerdown.stop @click="openBorderEditor" @keydown.enter.prevent="openBorderEditor" @keydown.space.prevent="openBorderEditor" />
                <rect v-if="state.showEditingAids && (projection || state.inspectorPanel !== 'border')" :rx="projection ? 0 : borderFrame.radius - roadBounds.x" pointer-events="none" :x="roadBounds.x" :y="roadBounds.y" :width="state.profile === 'compact' ? profile.width : roadBounds.width" :height="roadBounds.height" fill="none" stroke="#8495a855" stroke-width="2" stroke-dasharray="8 8" />
                <g v-if="!projection && state.showFavoriteZones && state.showEditingAids" aria-hidden="true" pointer-events="none">
                  <g v-if="state.profile === 'large'">
                    <g v-for="zone in quickSelectShelves" :key="zone.id">
                      <rect :x="zone.x" :y="zone.y" :width="zone.width" :height="zone.height" rx="28" fill="#b799ff0a" :stroke="zone.conflicts.length ? '#e2b886' : '#b799ff88'" stroke-width="2" stroke-dasharray="8 6" />
                      <text :x="zone.x + 16" :y="zone.y + 28" font-size="20" :fill="zone.conflicts.length ? '#e2b886' : '#d8c8ff'">{{ zone.label }}{{ zone.conflicts.length ? ' — speed widget overlap' : '' }}</text>
                    </g>
                    <g v-for="zone in favoriteZones" :key="zone.id">
                      <defs><mask :id="'favorite-area-' + zone.id" maskUnits="userSpaceOnUse">
                        <rect :x="zone.x" :y="zone.y" :width="zone.width" :height="zone.height" fill="white" />
                        <template v-for="widget in renderWidgets" :key="widget.id">
                          <rect v-if="zone.excludes?.includes(widget.id)" :x="previewX(widget.id)" :y="layout[widget.id].y" :width="widget.width" :height="widget.height" fill="black" />
                        </template>
                      </mask></defs>
                      <g :mask="'url(#favorite-area-' + zone.id + ')'">
                        <rect :x="zone.x" :y="zone.y" :width="zone.width" :height="zone.height" fill="#b799ff16" stroke="#b799ff88" :stroke-width="state.profile === 'large' ? 3 : 1" stroke-dasharray="5 5" />
                        <text :x="zone.x + zone.width / 2" :y="zone.y + zone.height - 8" text-anchor="middle" :font-size="state.profile === 'large' ? 20 : 10" fill="#d8c8ff">{{ zone.label }}</text>
                      </g>
                    </g>
                  </g>
                  <g v-else v-for="zone in profile.inputZones || []" :key="zone.id">
                    <rect :x="zone.x" :y="zone.y" :width="zone.width" :height="zone.height" fill="#b799ff16" stroke="#b799ff88" :stroke-width="state.profile === 'large' ? 3 : 1" stroke-dasharray="5 5" />
                    <text :x="zone.x + zone.width / 2" :y="zone.y + zone.height - 8" text-anchor="middle" :font-size="state.profile === 'large' ? 20 : 10" fill="#d8c8ff">{{ zone.label }}</text>
                  </g>
                </g>
                <g v-if="!projection && leadRows.length && !artLoading" class="gx-layout__widget" role="button" tabindex="0" style="cursor: pointer"
                  :class="{'is-editing': state.inspectorPanel === 'lead'}"
                  aria-label="Edit Lead Indicator" :aria-pressed="state.inspectorPanel === 'lead'"
                  :transform="'translate(' + (roadBounds.x + roadBounds.width * .48) + ' ' + (roadBounds.y + roadBounds.height * .53) + ') scale(' + (state.profile === 'compact' ? 1 : 3) + ')'"
                  @pointerdown.stop @click="openLeadEditor" @keydown.enter.prevent="openLeadEditor" @keydown.space.prevent="openLeadEditor">
                  <rect x="-32" y="-29" width="64" height="53" fill="transparent" />
                  <rect x="-25" y="4" width="50" height="4" rx="2" :fill="leadColor"
                    :opacity="displayValue('HideLeadMarker') === 'On' ? 1 : .45" />
                  <text v-if="leadPreviewLabel" y="20" text-anchor="middle" font-size="12" font-weight="600" fill="white"
                    stroke="#101014" stroke-width="2" paint-order="stroke">{{ leadPreviewLabel }}</text>
                  <rect class="gx-layout__selection" x="-29" y="-29" width="58" height="50" rx="4" fill="none" stroke="#b799ff" stroke-dasharray="3 2" />
                </g>
                <text v-if="artLoading" :x="profile.width / 2" :y="profile.height / 2" text-anchor="middle" dominant-baseline="middle"
                  :font-size="state.profile === 'compact' ? 16 : 40" font-weight="600" fill="#d8c8ff" role="status">Loading Widgets</text>
                <g v-for="widget in artLoading ? [] : renderWidgets" :key="widget.id" class="gx-layout__widget" :class="{'is-selected': state.drag?.id === widget.id, 'is-armed': state.touchArmed === widget.id, 'is-editing': state.showEditingAids && state.inspectorPanel === 'edit' && state.selected === widget.id}"
                  :transform="'translate(' + previewX(widget.id) + ' ' + layout[widget.id].y + ')'" tabindex="0" role="button"
                  :aria-label="widget.label + ', x ' + previewX(widget.id) + ', y ' + layout[widget.id].y +
                    (widget.frontmost ? '. Arrow keys move; Shift moves ten pixels; required and always frontmost widget.' :
                      widget.required ? '. Arrow keys move; Shift moves ten pixels; required widget.' : '. Arrow keys move; Shift moves ten pixels; Delete removes.')"
                  :aria-pressed="state.selected === widget.id" @focus="state.selected = widget.id" @keydown="onKey(widget.id, $event)"
                  @pointerdown="startDrag(widget.id, $event)">
                  <template v-if="widget.hitBands"><rect v-for="band in widget.hitBands" :key="band.x" class="gx-layout__hit" v-bind="band" fill="transparent" /></template>
                  <rect v-else class="gx-layout__hit" :rx="widget.shape === 'round' ? widget.width / 2 : 0" :y="-(widget.visualInsetTop || 0)" :width="widget.width" :height="widget.height + (widget.visualInsetTop || 0) + (widget.visualInsetBottom || 0)" fill="transparent" />
                  <LayoutWidgetPreview :widget="widget" pointer-events="none" :palette="widgetColors(widget.id)" :profile="state.profile" :scene="state.scene" :clock24-hour="!!state.draft.clock24Hour" :native="profile.runtimePreviewWidgets?.includes(widget.id)" :art="layers.art" />
                  <rect class="gx-layout__selection" v-bind="widget.outline" :rx="widget.shape === 'round' ? widget.width / 2 : widget.outline.rx" fill="none" stroke="#b799ff" :stroke-width="state.profile === 'large' ? 5 : 1.5" stroke-dasharray="6 4" />
                  <g v-if="widget.box && state.selected === widget.id && editable" class="gx-layout__resize" role="button" :aria-label="'Resize ' + widget.label"
                    :transform="'translate(' + widget.width + ' ' + widget.height + ')'" @pointerdown="startResize(widget.id, $event)">
                    <circle r="34" fill="transparent" /><circle r="16" fill="#b799ff" stroke="#16121f" stroke-width="4" />
                    <path d="M-6 6 L6 -6 M0 6 L6 0" stroke="#16121f" stroke-width="3" stroke-linecap="round" />
                  </g>
                </g>
                <g v-if="projection && !nativeBackdropReady" data-preview-source="fixed-wordmark" role="img" aria-label="StarPilot, fixed logo" pointer-events="none"
                  :transform="'translate(' + (profile.width - projectionWordmark.right) + ' ' + (profile.height - projectionWordmark.bottom) + ') scale(' + projectionWordmark.scale + ')'">
                  <svg v-for="(glyph, index) in projectionWordmark.glyphs" :key="index" :x="glyph.offsetX" :y="glyph.offsetY"
                    :width="glyph.width" :height="glyph.height" :viewBox="[glyph.x, glyph.y, glyph.width, glyph.height].join(' ')" aria-hidden="true">
                    <image href="./assets/starpilot-wordmark.png" width="1024" height="512" />
                  </svg>
                </g>
                <g v-if="state.showEditingAids && state.snapGuides.length" class="gx-layout__guides" aria-hidden="true" pointer-events="none">
                  <line v-for="guide in state.snapGuides" :key="guide.axis + guide.value" :class="'gx-layout__guide gx-layout__guide--' + guide.kind"
                    :x1="guide.axis === 'x' ? guide.value + previewShift(state.drag?.id) : 0" :x2="guide.axis === 'x' ? guide.value + previewShift(state.drag?.id) : profile.width"
                    :y1="guide.axis === 'y' ? guide.value : 0" :y2="guide.axis === 'y' ? guide.value : profile.height" vector-effect="non-scaling-stroke" />
                </g>
                <rect v-if="state.showEditingAids && selectionBox && !artLoading" class="gx-layout__outline" :x="selectionBox.x" :y="selectionBox.y" :width="selectionBox.width" :height="selectionBox.height" rx="4" fill="none" stroke="#d4baff" stroke-width="2" vector-effect="non-scaling-stroke" />
                </g>
              </svg>
              </div>
              <p v-if="state.scene === 'general'" class="gx-note gx-layout__scene-note">General preview · Pick a scenario above to test {{ layoutName }} on the road.</p>
              <p v-else class="gx-note gx-layout__scenario-note">One scenario · Edits your whole layout</p>
              <Teleport to="body"><div v-if="loupe" class="gx-layout__loupe" aria-hidden="true" :style="loupe.style">
                <svg :viewBox="loupe.viewBox" preserveAspectRatio="xMidYMid meet"><use href="#gx-layout-stage" /></svg>
              </div></Teleport>
              <!-- The Small screen is too short to carry the chip over the layout; it sits underneath instead. -->
              <span v-if="!projection && state.showFavoriteZones && state.showEditingAids && state.profile === 'compact'" class="gx-layout__stage-chip gx-layout__stage-chip--below gx-pill" aria-hidden="true"><i class="bi bi-grid-3x3-gap"></i>Tap areas</span>
              <GxCollapse><div v-show="state.tipsOpen" id="gx-layout-tips" class="gx-layout__tips">
                <p class="gx-note">Drag widgets to place them. Behind them is the comma's own screen for the chosen scene, including its border, road and alerts. Readings are samples.</p>
                <p class="gx-note">Widgets snap to the screen edges, the center and other widgets. Turn snapping off with the magnet button, or hold Option (Alt) while dragging.</p>
              <p class="gx-note">General preview shows samples of all enabled widgets together. Scenarios hide widgets that would be absent, and the eyes follow the scenario. Eye changes stay with that scenario; your General preview eyes are remembered.</p>
              <p v-if="selectedWidget?.kind === 'weather'" class="gx-note">Weather data by <a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">Open-Meteo</a>. Uses your GPS area when enabled; updates in the background about every 10 minutes.</p>
              <p class="gx-note">The stopped timer appears in General preview and Stopped timer. Turn off editing aids to see the screen without outlines and guides.</p>
              <p class="gx-note">The steering wheel and driver monitoring icon can be resized in each layout.{{ projection ? ' Drag the corner to resize the map, PiP views, and turn-by-turn card. The map also has adjustable opacity.' : profile.widgets.nav_map ? ' The map overlay has adjustable size and opacity.' : '' }} Existing display preferences and driving state still control when widgets appear.</p>
              <p v-if="!projection && state.showFavoriteZones" class="gx-note">Favorite tap areas apply to enabled slots. Speed-limit controls and the steering wheel take priority when the drawer is closed.</p>
              </div></GxCollapse>
              <GxNotice v-if="state.placementError" tone="warn">{{ state.placementError }}</GxNotice>
              <GxNotice v-else-if="roadCardWarning" tone="warn">{{ roadCardWarning }}</GxNotice>
            </section>
            <section class="gx-card gx-layout__inspector" aria-label="Widget placement" @focusin="revealField"> <!-- codespell:ignore focusin -->
              <nav ref="sections" class="gx-layout__switcher gx-layout__sections gx-settings-tabs gx-segmented" :class="{'is-stuck': state.stuck.sections}" aria-label="Editor sections">
                <button class="gx-btn gx-btn--tonal" :aria-pressed="state.inspectorPanel === 'widgets'" :disabled="!!state.drag || !!state.layerDrag" @click="state.inspectorPanel = 'widgets'">Widgets</button>
                <button class="gx-btn gx-btn--tonal" :aria-pressed="['edit', 'lead'].includes(state.inspectorPanel)" :disabled="!!state.drag || !!state.layerDrag" @click="state.inspectorPanel === 'lead' ? revealEditPanel() : openEditPanel()"><span>Edit<span class="gx-layout__long"> widget</span></span></button>
                <button v-if="!projection" class="gx-btn gx-btn--tonal" :aria-pressed="state.inspectorPanel === 'border'" :disabled="!!state.drag || !!state.layerDrag" @click="openBorderEditor">Border</button>
                <button v-if="!projection" class="gx-btn gx-btn--tonal" :aria-pressed="state.inspectorPanel === 'road'" :disabled="!!state.drag || !!state.layerDrag" @click="state.inspectorPanel = 'road'"><span>Road<span class="gx-layout__long"> colors</span></span></button>
                <button v-if="projection" class="gx-btn gx-btn--tonal" :aria-pressed="state.inspectorPanel === 'display'" :disabled="!!state.drag || !!state.layerDrag" @click="state.inspectorPanel = 'display'">Options</button>
              </nav>
              <div v-show="state.inspectorPanel === 'widgets'" class="gx-layout__panel">
              <div ref="widgetsHelp" class="gx-layout__subhead gx-layout__help-anchor"><h3>Widgets</h3><span>{{ activeWidgets.length }} active</span>
                <button class="gx-icon-btn gx-layout__info" type="button" :aria-expanded="state.widgetsHelpOpen" aria-controls="gx-layout-widgets-help" aria-label="How the widget list works" title="How the widget list works" @click="toggleFloating('widgetsHelpOpen', 'widgetsHelp')"><i class="bi bi-info-circle" aria-hidden="true"></i></button>
                <GxCollapse><div v-show="state.widgetsHelpOpen" id="gx-layout-widgets-help" class="gx-layout__popover gx-popover" @click="closeFloating('widgetsHelpOpen')" @keydown.esc="closeFloating('widgetsHelpOpen')">
                  <p>Tap a widget to edit it.</p><p>Drag ⠿ to reorder. The top row is in front, and alerts stay above all widgets. Each Adj Spot Camera can be locked to the front; unlock it to move widgets above.</p><p>The eyes follow the chosen scenario. Choose General preview to arrange every enabled widget. Hiding a widget with the eye affects only this scenario's preview.</p>
                </div></GxCollapse>
              </div>
              <div v-if="!projection && leadRows.length" class="gx-actions">
                <button class="gx-btn gx-btn--tonal" type="button" :disabled="!!state.drag || !!state.layerDrag" @click="openLeadEditor">Lead Indicator</button>
              </div>
              <div class="gx-layout__widget-list"><div v-for="widget in listWidgets" :key="widget.id" class="gx-layout__layer" :data-layer-id="widget.id"
                :class="{'is-dragging': state.layerDrag?.id === widget.id && state.layerDrag?.moved, 'is-drop-target': state.layerDrag?.target === widget.id && state.layerDrag?.id !== widget.id, 'is-drop-after': state.layerDrag?.after}">
                <button class="gx-layout__row-grip gx-icon-btn" type="button"
                  :aria-label="widget.frontmost ? widget.label + ' is pinned above all widgets' : layerFixed(widget.id) ? widget.label + ' is locked in front' : 'Reorder ' + widget.label"
                  :disabled="!editAvailable || !!state.drag || layerFixed(widget.id)"
                  :title="widget.frontmost ? 'Always above other widgets' : layerFixed(widget.id) ? 'Locked in front. Unlock to reorder.' : 'Drag to reorder. Up and down keys reorder.'"
                  @pointerdown="startLayerDrag($event, widget.id)" @pointermove="moveLayerDrag($event)"
                  @pointerup="endLayerDrag($event)" @pointercancel="endLayerDrag($event, true)" @lostpointercapture="endLayerDrag($event, true)"
                  @keydown="layerKey($event, widget.id)" @click="layerClick($event, widget.id)"><span aria-hidden="true">{{ layerFixed(widget.id) ? '↑' : '⠿' }}</span></button>
                <button class="gx-layout__layer-name" type="button" :aria-pressed="state.selected === widget.id" :disabled="!!state.drag || !!state.layerDrag"
                  @click="selectWidget(widget.id)">{{ widget.label }}</button>
                <button v-if="cameraIds.includes(widget.id)" class="gx-layout__visibility gx-icon-btn" type="button" :disabled="!editAvailable || !!state.drag || !!state.layerDrag"
                  :aria-label="cameraLocked(widget.id) ? 'Unlock ' + widget.label : 'Lock ' + widget.label + ' in front'" :title="cameraLocked(widget.id) ? 'Locked in front. Tap to unlock.' : 'Tap to lock in front.'"
                  :aria-pressed="cameraLocked(widget.id)" @click="toggleCameraLock(widget.id)">
                  <i class="bi" :class="cameraLocked(widget.id) ? 'bi-lock-fill' : 'bi-unlock'" aria-hidden="true"></i>
                </button>
                <button v-if="!projection || widget.id !== 'car_exit'" class="gx-layout__visibility gx-icon-btn" type="button" :disabled="!!state.drag || !!state.layerDrag || sceneHidden(widget.id)"
                  :aria-label="visibilityTitle(widget.id, widget.label)"
                  :title="visibilityTitle(widget.id, widget.label)"
                  :aria-pressed="!previewHidden(widget.id)" @click="togglePreviewVisibility(widget.id)">
                  <i class="bi" :class="previewHidden(widget.id) ? 'bi-eye-slash' : 'bi-eye'" aria-hidden="true"></i>
                </button>
                <button v-if="!widget.required" class="gx-layout__remove gx-icon-btn" type="button" :aria-label="'Remove ' + widget.label" :disabled="!editAvailable || !!state.drag || !!state.layerDrag"
                  @click="requestRemove(widget.id)"><span aria-hidden="true">−</span></button>
                <span v-else class="gx-note gx-layout__required" title="This control cannot be removed or placed below another widget.">Required</span>
              </div></div>
              <Teleport to="body"><div v-if="state.layerDrag?.moved" class="gx-layout__drag-ghost" aria-hidden="true"
                :style="{left: state.layerDrag.x + 'px', top: state.layerDrag.y + 'px', width: state.layerDrag.width + 'px'}">
                <span aria-hidden="true">⠿</span><strong>{{ selectedWidget.label }}</strong><span>↕</span>
              </div></Teleport>
              <div class="gx-layout__tray" role="group" aria-labelledby="gx-layout-tray-title">
                <div class="gx-layout__subhead"><h4 id="gx-layout-tray-title">Inactive widgets</h4><span>{{ inactiveWidgets.length }}</span></div>
                <p v-if="inactiveWidgets.length" class="gx-note">Drag a widget onto the preview, or tap + to add it.</p>
                <div v-if="inactiveWidgets.length" class="gx-layout__chips">
                  <div v-for="widget in inactiveWidgets" :key="widget.id" class="gx-layout__tray-item">
                    <button class="gx-layout__drag-handle" type="button" :disabled="!editAvailable" :aria-label="'Drag ' + widget.label + ' onto preview'"
                      @pointerdown="startDrag(widget.id, $event, true)"><i class="bi bi-grip-vertical" aria-hidden="true"></i></button><span class="gx-layout__inactive-name">{{ widget.label }}</span>
                    <button class="gx-icon-btn gx-layout__chip-add" type="button" :aria-label="'Add ' + widget.label" :title="'Add ' + widget.label" :disabled="!editAvailable || !!state.drag" @click="add(widget.id)"><i class="bi bi-plus-lg" aria-hidden="true"></i></button>
                  </div>
                </div>
                <p v-else class="gx-note">All available widgets are on this layout.</p>
              </div>
              <button class="gx-btn gx-btn--tonal gx-layout__reset" type="button" :disabled="!editAvailable || !!state.drag" @click="resetLayout">Reset this layout</button>
              </div>
              <div v-show="state.inspectorPanel === 'edit'" ref="editPanel" class="gx-layout__panel gx-layout__edit">
                <label class="gx-layout__widget-picker"><span class="gx-layout__picker-head">Selected widget<span v-if="selectedWidget && selectedPosition.enabled" class="gx-note">{{ selectedSize[0] }} × {{ selectedSize[1] + (selectedWidget.box ? 0 : selectedWidget.visualInsetTop || 0) }} px</span></span><GalaxySelect class="gx-field gx-field--full" :value="state.selected" :disabled="!!state.drag" @change="state.selected = $event.target.value">
                  <option v-for="widget in widgets" :key="widget.id" :value="widget.id">{{ widget.label }}{{ layout[widget.id].enabled ? '' : ' · Inactive' }}</option>
                </GalaxySelect></label>
                <label v-if="projection && selectedWidget?.kind === 'zerog_card'">
                  <input type="checkbox" :checked="selectedPosition.enabled" :disabled="!editAvailable || !!state.drag"
                    @change="$event.target.checked ? add(state.selected) : remove()"> Show on StarPort
                </label>
                <div v-else-if="selectedWidget && !selectedPosition.enabled" class="gx-layout__panel"><p class="gx-note">Add this widget to edit its position and colors.</p><button class="gx-btn" :disabled="!editAvailable" @click="add(state.selected)">Add to layout</button></div>
              <p v-if="selectedWidget && selectedPosition.enabled && sceneHidden(state.selected)" class="gx-note">This widget is hidden in this scenario. <button class="gx-btn gx-btn--tonal" type="button" :disabled="!!state.drag || !!state.layerDrag" @click="state.scene = 'general'">Edit in General preview</button></p>
              <div v-if="selectedWidget && selectedPosition.enabled" class="gx-layout__position">
                <label v-if="selectedWidget.resizable">Size
                  <input class="gx-field" type="number" step="1" :min="selectedWidget.resizable.min" :max="selectedWidget.resizable.max"
                    :value="selectedPosition.size" :disabled="!editAvailable || !!state.drag" @change="resizeSelected($event)"></label>
                <input v-if="selectedWidget.resizable" class="gx-slider" :style="sliderFill(selectedPosition.size, selectedWidget.resizable.min, selectedWidget.resizable.max)" type="range" step="1" aria-label="Size" :min="selectedWidget.resizable.min" :max="selectedWidget.resizable.max"
                  :value="selectedPosition.size" :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @input="sizeSlider($event)" @change="finishColorEdit" @blur="finishColorEdit">
                <template v-if="selectedWidget.kind === 'uniden_alerts'">
                  <label for="layout-uniden-scale">Size · {{ selectedPosition.scale }}%</label>
                  <input id="layout-uniden-scale" class="gx-slider" :style="sliderFill(selectedPosition.scale, 50, 150)" type="range" min="50" max="150" step="5"
                    :value="selectedPosition.scale" :disabled="!editAvailable"
                    @input="setUnidenDisplay('scale', Number($event.target.value))" @change="finishColorEdit" @blur="finishColorEdit" />
                  <label for="layout-uniden-transparency">Background transparency · {{ selectedPosition.transparency }}%</label>
                  <input id="layout-uniden-transparency" class="gx-slider" :style="sliderFill(selectedPosition.transparency, 0, 100)" type="range" min="0" max="100" step="1"
                    :value="selectedPosition.transparency" :disabled="!editAvailable"
                    @input="setUnidenDisplay('transparency', Number($event.target.value))" @change="finishColorEdit" @blur="finishColorEdit" />
                  <p class="gx-note">0% is solid; 100% removes the background. Text and arrows stay visible.</p>
                  <GalaxySettingRow feedback="draft" :row="switchRow('Hide when no alert', selectedPosition.hide_when_no_alert === true)" :index="0"
                    :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setUnidenDisplay('hide_when_no_alert', value === 'On')" />
                  <p class="gx-note">Hide quiet and disconnected cards. Turn off to show detector readiness and connection status.</p>
                  <p class="gx-note">Which alerts appear is set in Uniden Preferences, under On the screen. It applies to this widget and the full-screen warning.</p>
                </template>
                <template v-if="selectedWidget.opacity">
                  <label for="layout-widget-opacity">{{ selectedWidget.box ? 'Map opacity' : ['cruise_limits', 'current_speed', 'jetlink_status', 'network_signal'].includes(selectedWidget.kind) ? 'Background opacity' : 'Opacity' }} · {{ selectedPosition.opacity }}%</label>
                  <input id="layout-widget-opacity" class="gx-slider" :style="sliderFill(selectedPosition.opacity, selectedWidget.opacity.min, selectedWidget.opacity.max)" type="range" step="1" :min="selectedWidget.opacity.min" :max="selectedWidget.opacity.max"
                    :value="selectedPosition.opacity" :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @input="opacityInput($event)" @change="finishColorEdit" @blur="finishColorEdit">
                </template>
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.backgroundToggle" :row="switchRow('Show background', selectedPosition.background === true)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetBackground(value)" />
                <div v-if="selectedWidget.sizes" class="gx-layout__favorite-display">
                  <span>{{ sizeChoice.label }}</span>
                  <div class="gx-segment gx-segmented" role="group" :aria-label="selectedWidget.label + ' ' + sizeChoice.label.toLowerCase()">
                    <button v-for="size in sizeChoice.options" :key="size" class="gx-btn" type="button"
                      :class="{ 'gx-btn--tonal': !(selectedPosition.size === size) }"
                      :aria-pressed="selectedPosition.size === size" :disabled="!editAvailable || !!state.drag || !!state.layerDrag"
                      @click="setWidgetSize(size)">{{ size[0].toUpperCase() + size.slice(1) }}</button>
                  </div>
                </div>
                <template v-if="selectedWidget.scale">
                  <label for="layout-widget-scale">Size · {{ selectedPosition.scale }}%</label>
                  <input id="layout-widget-scale" class="gx-slider" :style="sliderFill(selectedPosition.scale, selectedWidget.scale.min, selectedWidget.scale.max)" type="range" step="5" :min="selectedWidget.scale.min" :max="selectedWidget.scale.max"
                    :value="selectedPosition.scale" :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @input="scaleInput($event)" @change="finishColorEdit" @blur="finishColorEdit">
                </template>
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.collapseToggle" :row="switchRow('Collapse when paused', selectedPosition.collapse === true)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetCollapse(value)" />
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.bluetoothToggle" :row="switchRow('Show Bluetooth connections', selectedPosition.bluetooth !== false)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetToggle('bluetooth', value)" />
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.wifiNameHeight" :row="switchRow('Show Wi-Fi network name', selectedPosition.wifiName === true)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetToggle('wifiName', value)" />
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.promptToggles" :row="switchRow('Suggest for turns', selectedPosition.turns === true)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetToggle('turns', value)" />
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.promptToggles" :row="switchRow('Suggest for lane changes', selectedPosition.lanes === true)" :index="1"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetToggle('lanes', value)" />
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.promptToggles" :row="switchRow('Play chime', selectedPosition.chime === true)" :index="2"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWidgetToggle('chime', value)" />
                <p v-if="selectedWidget.defaultAnchor === 'driver_side'" class="gx-note">The default position follows the driver’s side. A moved position stays where you place it.</p>
                <p v-if="selectedWidget.note" class="gx-note">{{ selectedWidget.note }}</p>
                <div v-if="selectedWidget.kind === 'clock'" class="gx-row"><div class="gx-row__info"><span class="gx-row__label">Use 24-hour time</span></div>
                  <label class="gx-switch"><input type="checkbox" role="switch" aria-label="Use 24-hour time" :checked="!!state.draft.clock24Hour" :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @change="setClock24Hour"><span class="gx-switch__track"></span><span class="gx-switch__thumb"></span></label></div>
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.kind === 'nav_map'" :row="{label: 'Map orientation', value: state.draft.mapNorthUp === true ? 'North Up' : 'Heading Up', choices: ['Heading Up', 'North Up'], available: true, action: true, reason: 'North Up keeps street names upright and turns only the car marker. Heading Up turns the map so travel is toward the top.'}" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setMapNorthUp(value === 'North Up')" />
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.kind === 'cruise_limits'" :row="switchRow('Show Speed-Limit Sources', state.draft.speedSources === true)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setSpeedSources('speedSources', value === 'On')" />
                <GalaxySettingRow feedback="draft" v-if="selectedWidget.kind === 'cruise_limits' && state.draft.speedSources === true" :row="switchRow('Show as Separate Card', state.draft.speedSourcesCard === true)" :index="1"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setSpeedSources('speedSourcesCard', value === 'On')" />
                <GalaxySettingRow feedback="draft" v-if="!projection && state.profile === 'large' && selectedWidget.kind === 'pip_camera'" :row="switchRow('Glass highlight', state.draft.pipHighlight === true, 'The soft shine on the round camera bubble.')" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setPipHighlight(value === 'On')" />
                <GalaxySettingRow feedback="draft" v-if="!projection && ['nav_card', 'nav_chip'].includes(selectedWidget.kind)" :row="switchRow('Only when needed', state.draft.navAutoHide === true, 'Show only the turn icon between turns, and pop out when a turn, maneuver or lane change is coming up.')" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setNavAutoHide(value === 'On')" />
                <GalaxySettingRow feedback="draft" v-if="!projection && state.profile === 'compact' && ['nav_card', 'nav_chip'].includes(selectedWidget.kind) && state.draft.navAutoHide === true" :row="{label: 'Pop-out', value: state.draft.navPopout === 'pill' ? 'Compact' : 'Full card', choices: ['Full card', 'Compact'], available: true, action: true, reason: 'Compact grows the Nav indicator into an arrow and distance; Full card opens the Turn-by-turn card at its own spot.'}" :index="1"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setNavPopout(value === 'Compact' ? 'pill' : 'card')" />
                <div v-if="selectedWidget.kind === 'current_speed'" class="gx-layout__favorite-display">
                  <span>Show</span>
                  <div class="gx-segment gx-segmented" role="group" aria-label="Speed and MAX display">
                    <button v-for="choice in speedDisplayChoices" :key="choice.id" class="gx-btn" type="button"
                      :class="{ 'gx-btn--tonal': !(speedDisplay === choice.id) }" :aria-pressed="speedDisplay === choice.id"
                      :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @click="setSpeedDisplay(choice.id)">{{ choice.label }}</button>
                  </div>
                </div>
                <GalaxySettingRow feedback="draft" v-if="canRotateWheel" :row="switchRow('Rotate with steering', selectedPosition.rotate === true, 'Device only. Layout backups do not include this option.')" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setWheelRotation(value)" />
                <GalaxySettingRow feedback="draft" v-if="projection && selectedWidget.kind === 'steering_wheel'" :row="switchRow('Brake & Acceleration Colors', state.draft.wheelPedalFeedback === true)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setProjectionDisplay('wheelPedalFeedback', value)" />
                <GalaxySettingRow feedback="draft" v-if="!projection && selectedWidget.kind === 'steering_wheel' && displayRow('ShowBrakeStatus')" :row="switchRow('Brake & Acceleration Colors', displayValue('ShowBrakeStatus') === 'On')" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag || !displayAvailable(displayRow('ShowBrakeStatus'))" :save-value="(index, value) => setDisplay('ShowBrakeStatus', value)" />
                <GalaxySettingRow feedback="draft" v-if="!projection && selectedWidget.kind === 'steering_wheel' && displayRow('WheelBrakeLights')" :row="switchRow('Light wheel with brake lights', displayValue('WheelBrakeLights') === 'On')" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag || !displayAvailable(displayRow('WheelBrakeLights'))" :save-value="(index, value) => setDisplay('WheelBrakeLights', value)" />
                <div v-if="!projection && selectedWidget.stack && state.profile === 'compact' && displayRow('StockConfidenceBallWidget')" class="gx-layout__favorite-display">
                  <span>Style</span>
                  <div class="gx-segment gx-segmented" role="group" aria-label="Model confidence style">
                    <button v-for="choice in [['On', 'StarPilot widgets'], ['Off', 'Stock confidence ball']]" :key="choice[0]" class="gx-btn" type="button"
                      :class="{ 'gx-btn--tonal': !(displayValue('StockConfidenceBallWidget') === choice[0]) }"
                      :aria-pressed="displayValue('StockConfidenceBallWidget') === choice[0]"
                      :disabled="!editAvailable || !!state.drag || !!state.layerDrag || !displayAvailable(displayRow('StockConfidenceBallWidget'))"
                      @click="setDisplay('StockConfidenceBallWidget', choice[0])">{{ choice[1] }}</button>
                  </div>
                </div>
                <p v-if="!projection && stockConfidence && selectedWidget.stack && state.profile === 'compact'" class="gx-note">The stock confidence ball replaces the slowdown icon on the road.</p>
                <div v-if="projection && selectedWidget.iconSize" class="gx-layout__favorite-display">
                  <span>Show as</span>
                  <div class="gx-segment gx-segmented" role="group" :aria-label="selectedWidget.label + ' display'">
                    <button v-for="display in ['icons', 'words']" :key="display" class="gx-btn" type="button"
                      :class="{ 'gx-btn--tonal': !(selectedPosition.display === display) }"
                      :aria-pressed="selectedPosition.display === display" :disabled="!editAvailable || !!state.drag || !!state.layerDrag"
                      @click="setFavoriteDisplay(display)">{{ display === 'icons' ? 'Icons' : 'Words' }}</button>
                  </div>
                </div>
                <div class="gx-layout__coordinates"><label>X<input class="gx-field" type="number" step="1" :min="limits.minX" :max="limits.maxX" :value="selectedPosition.x" :disabled="!editAvailable || !!state.drag" @change="positionInput('x', $event)"></label>
                  <label>Y<input class="gx-field" type="number" step="1" :min="limits.minY" :max="limits.maxY" :value="selectedPosition.y" :disabled="!editAvailable || !!state.drag" @change="positionInput('y', $event)"></label><template v-if="selectedWidget.box">
                  <label>Width<input class="gx-field" type="number" :step="selectedWidget.kind === 'zerog_card' ? 1 : 10" :min="selectedWidget.box.minWidth" :max="selectedWidget.box.maxWidth" :value="selectedPosition.width" :disabled="!editAvailable || !!state.drag" @change="boxInput('width', $event)"></label>
                  <label>Height<input class="gx-field" type="number" :step="selectedWidget.kind === 'zerog_card' ? 1 : 10" :min="selectedWidget.box.minHeight" :max="selectedWidget.box.maxHeight" :value="selectedPosition.height" :disabled="!editAvailable || !!state.drag" @change="boxInput('height', $event)"></label></template></div>
                <template v-if="selectedWidget.box">
                  <label :for="'layout-box-width'">Width · {{ selectedPosition.width }}</label>
                  <input id="layout-box-width" class="gx-slider" :style="sliderFill(selectedPosition.width, selectedWidget.box.minWidth, selectedWidget.box.maxWidth)" type="range" :step="selectedWidget.kind === 'zerog_card' ? 1 : 10" :min="selectedWidget.box.minWidth" :max="selectedWidget.box.maxWidth"
                    :value="selectedPosition.width" :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @input="boxSlider('width', $event)" @change="finishColorEdit" @blur="finishColorEdit">
                  <label :for="'layout-box-height'">Height · {{ selectedPosition.height }}</label>
                  <input id="layout-box-height" class="gx-slider" :style="sliderFill(selectedPosition.height, selectedWidget.box.minHeight, selectedWidget.box.maxHeight)" type="range" :step="selectedWidget.kind === 'zerog_card' ? 1 : 10" :min="selectedWidget.box.minHeight" :max="selectedWidget.box.maxHeight"
                    :value="selectedPosition.height" :disabled="!editAvailable || !!state.drag || !!state.layerDrag" @input="boxSlider('height', $event)" @change="finishColorEdit" @blur="finishColorEdit">
                  <span class="gx-note">Smaller sizes let more of the road show through.</span>
                </template>
                <span class="gx-note gx-layout__keys-note">Use arrow keys on a preview widget to move 1 pixel, or Shift + arrow for 10.</span>
                <section v-if="!projection && colorFields.length" class="gx-layout__colors" :aria-label="selectedWidget.label + ' colors'">
                  <div class="gx-layout__subhead"><h4>{{ selectedWidget.label }} colors</h4><button class="gx-btn gx-btn--tonal" type="button" :disabled="!editAvailable" @click="resetColors" aria-label="Reset widget colors" title="Reset widget colors">Reset</button></div>
                  <p class="gx-note">Changes this widget in the {{ state.profile === 'large' ? 'Big' : 'Small' }} layout only. Status indicators keep their meaning.</p>
                  <div class="gx-layout__palette"><div v-for="field in colorFields" :key="field.id" class="gx-layout__color" :class="{'is-open': state.openColor === 'widget:' + field.id}">
                    <button class="gx-layout__color-row" type="button" :aria-expanded="state.openColor === 'widget:' + field.id" :aria-controls="'layout-color-panel-' + field.id" @click="toggleColor('widget:' + field.id)">
                      <span class="gx-layout__swatch" :style="{'--swatch': selectedColors[field.id]}" aria-hidden="true"></span>
                      <span class="gx-layout__color-name">{{ field.label }}</span>
                      <span class="gx-layout__color-value">{{ selectedColors[field.id].slice(0,7) }}</span>
                      <span class="gx-layout__color-alpha">{{ Math.round(alpha(selectedColors[field.id]) / 255 * 100) }}%</span>
                      <i class="bi bi-chevron-down" aria-hidden="true"></i>
                    </button>
                    <div v-if="state.openColor === 'widget:' + field.id" :id="'layout-color-panel-' + field.id" class="gx-layout__color-editor">
                    <label class="gx-sr-only" :for="'layout-color-' + field.id">{{ field.label }} hex</label><div class="gx-layout__color-values">
                      <input type="color" :aria-label="field.label + ' color'" :value="selectedColors[field.id].slice(0,7)" :disabled="!editAvailable || !!state.drag" @input="colorRgb(field.id, $event)" @change="finishColorEdit" @blur="finishColorEdit">
                      <input :id="'layout-color-' + field.id" class="gx-field" type="text" spellcheck="false" maxlength="9" :value="selectedColors[field.id]" :disabled="!editAvailable || !!state.drag" @change="colorText(field.id, $event)"></div>
                    <label :for="'layout-alpha-' + field.id">Opacity · {{ Math.round(alpha(selectedColors[field.id]) / 255 * 100) }}%</label>
                    <input :id="'layout-alpha-' + field.id" class="gx-slider" :style="sliderFill(alpha(selectedColors[field.id]), 0, 255)" type="range" min="0" max="255" step="1" :value="alpha(selectedColors[field.id])" :disabled="!editAvailable || !!state.drag" @input="colorAlpha(field.id, $event)" @change="finishColorEdit" @blur="finishColorEdit">
                    <p v-if="!alpha(selectedColors[field.id])" class="gx-note">Hidden at 0%. Picking a color makes it visible.</p>
                    </div>
                  </div></div>
                  <GxNotice tone="danger" v-if="state.colorError">{{ state.colorError }}</GxNotice>
                </section>
                <p v-if="!projection && !colorFields.length" class="gx-note">This widget uses its original status colors.</p>
              </div>
              </div>
              <section v-if="!projection && state.inspectorPanel === 'border'" ref="borderPanel" class="gx-layout__panel gx-layout__edit" aria-label="Edit Screen Border">
                <div class="gx-layout__subhead"><h4>Screen Border</h4></div>
                <label for="layout-border-width">Width · {{ borderWidth }}%</label>
                <input id="layout-border-width" class="gx-slider" :style="sliderFill(borderWidth, 50, 100)" type="range" min="50" max="100" step="5" :value="borderWidth"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag"
                  @input="setBorderWidth($event.target.valueAsNumber)" @change="finishColorEdit" @blur="finishColorEdit">
                <p class="gx-note">Applies to both comma layouts. The border stays in place and keeps its status colors.</p>
                <GalaxySettingRow feedback="draft" :row="switchRow('Reduce border animations', state.draft.reduceBorderAnimations === true)" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(_, value) => setBorderMotion('reduceBorderAnimations', value === 'On')" />
                <p class="gx-note">One sweep per state change. Boost and curve glows still play.</p>
                <GalaxySettingRow feedback="draft" :row="switchRow('Turn off border animations', state.draft.disableBorderAnimations === true)" :index="1"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(_, value) => setBorderMotion('disableBorderAnimations', value === 'On')" />
                <p class="gx-note">Overrides Reduce. Keeps the gradient, side indicators and widget bar movement without sweeps or glow.</p>
              </section>
              <section v-if="!projection && state.inspectorPanel === 'lead'" ref="leadPanel" class="gx-layout__panel gx-layout__edit" aria-label="Edit Lead Indicator">
                <div class="gx-layout__subhead"><h4>Lead Indicator</h4></div>
                <GalaxySettingRow feedback="draft" v-for="(row, index) in leadRows" :key="row.key" :row="displaySettingRow(row)" :index="index"
                  :disabled="!editable || !!state.drag || !!state.layerDrag || !displayAvailable(row)" :save-value="(_, value) => setDisplay(row.key, value)" />
                <div class="gx-actions">
                  <label for="layout-lead-color">Marker color</label>
                  <input id="layout-lead-color" type="color" :value="leadColor.slice(0, 7)" :disabled="!editable || !!state.drag || !!state.layerDrag"
                    @input="roadColor('leadMarker', $event.target.value + 'FF', 'leadMarker')" @change="finishColorEdit" @blur="finishColorEdit" />
                  <button class="gx-btn gx-btn--tonal" type="button" :disabled="!editable || !roadStyle.leadMarker" @click="resetLeadColor">Reset color</button>
                </div>
              </section>
              <section v-if="!projection" v-show="state.inspectorPanel === 'road'" class="gx-layout__colors" aria-label="Path and lane colors">
                <div class="gx-layout__subhead"><h4>Path &amp; Lane Colors</h4><button class="gx-btn gx-btn--tonal" type="button" :disabled="!editAvailable || !!state.drag" @click="resetRoad" aria-label="Reset road colors" title="Reset road colors">Reset</button></div>
                <GalaxySettingRow feedback="draft" :row="switchRow('Blind-Spot Lane Shading', state.draft.blindSpotLaneShading === true, 'Shade the adjacent lane red when a vehicle is detected in your blind spot. Applies to both comma layouts.')" :index="0"
                  :disabled="!editAvailable || !!state.drag || !!state.layerDrag" :save-value="(_, value) => setBlindSpotLaneShading(value === 'On')" />
                <label>Path style<GalaxySelect class="gx-field gx-field--full" :value="roadMode" :disabled="!editAvailable || !!state.drag" @change="setRoadMode($event.target.value)">
                  <option value="acceleration">Acceleration colors</option>
                  <option value="color">Custom color</option><option value="rainbow">Rainbow Road</option>
                </GalaxySelect></label>
                <p class="gx-note">These colors apply to this layout only. The preview uses a sample road.</p>
                <details class="gx-layout__help"><summary>About path &amp; lane colors</summary><div>
                <p class="gx-note">Choose how the path is colored. Acceleration colors change with acceleration and braking. Custom color stays one color. Rainbow Road shows a moving rainbow.</p>
                <p class="gx-note">{{ state.profile === 'large' ? 'Path border colors the strips along the path. Lane lines keep their own color.' : 'Lane marking colors apply to the lines beside your lane and the outer lines separately.' }} Blue lane-centering and orange steering-effort indicators stay blue and orange.</p>
                </div></details>
                <div class="gx-layout__palette"><div v-for="field in state.data.metadata.roadColorFields" :key="field.id" class="gx-layout__color" :class="{'is-open': state.openColor === 'road:' + field.id}">
                  <button class="gx-layout__color-row" type="button" :aria-expanded="state.openColor === 'road:' + field.id" :aria-controls="'road-color-panel-' + field.id" @click="toggleColor('road:' + field.id)">
                    <span class="gx-layout__swatch" :style="{'--swatch': roadColors[field.id]}" aria-hidden="true"></span>
                    <span class="gx-layout__color-name">{{ roadLabel(field.id) }}</span>
                    <span class="gx-layout__color-value">{{ roadColors[field.id].slice(0,7) }}</span>
                    <span class="gx-layout__color-alpha">{{ Math.round(alpha(roadColors[field.id]) / 255 * 100) }}%</span>
                    <i class="bi bi-chevron-down" aria-hidden="true"></i>
                  </button>
                  <div v-if="state.openColor === 'road:' + field.id" :id="'road-color-panel-' + field.id" class="gx-layout__color-editor">
                  <label class="gx-sr-only" :for="'road-color-' + field.id">{{ roadLabel(field.id) }} hex</label><div class="gx-layout__color-values">
                    <input type="color" :aria-label="roadLabel(field.id) + ' color'" :value="roadColors[field.id].slice(0,7)" :disabled="!editAvailable || !!state.drag" @input="roadRgb(field.id, $event)" @change="finishColorEdit" @blur="finishColorEdit">
                    <input :id="'road-color-' + field.id" class="gx-field" type="text" spellcheck="false" maxlength="9" :value="roadColors[field.id]" :disabled="!editAvailable || !!state.drag" @change="roadColor(field.id, $event.target.value.trim())"></div>
                  <label :for="'road-alpha-' + field.id">Opacity · {{ Math.round(alpha(roadColors[field.id]) / 255 * 100) }}%</label>
                  <input :id="'road-alpha-' + field.id" class="gx-slider" :style="sliderFill(alpha(roadColors[field.id]), 0, 255)" type="range" min="0" max="255" step="1" :value="alpha(roadColors[field.id])" :disabled="!editAvailable || !!state.drag" @input="roadAlpha(field.id, $event)" @change="finishColorEdit" @blur="finishColorEdit">
                  </div>
                </div></div>
                <GxNotice tone="danger" v-if="state.colorError">{{ state.colorError }}</GxNotice>
              </section>
            <section v-if="projection" v-show="state.inspectorPanel === 'display'" class="gx-layout__colors gx-layout__display" aria-label="StarPort screen options">
              <div class="gx-layout__subhead"><h4>StarPort screen options</h4></div>
              <p class="gx-note">Only the StarPort screen uses these. The comma screen has its own options on the Comma tab. Save to apply.</p>
              <h5 class="gx-layout__display-group">Alerts and borders</h5>
              <p class="gx-note">Personality alerts follow the comma screen setting.</p>
              <GalaxySettingRow feedback="draft" :row="switchRow('Red Blind-Spot Border', state.draft.blindSpotBorder === true)" :index="1"
                :disabled="!editable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setProjectionDisplay('blindSpotBorder', value)" />
              <GalaxySettingRow feedback="draft" :row="switchRow('Amber Signal Border', state.draft.signalBorder === true)" :index="2"
                :disabled="!editable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setProjectionDisplay('signalBorder', value)" />
              <h5 class="gx-layout__display-group">Lead car</h5>
              <GalaxySettingRow feedback="draft" :row="switchRow('Lead Indicator', state.draft.leadIndicator === true)" :index="0"
                :disabled="!editable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setProjectionDisplay('leadIndicator', value)" />
              <GalaxySettingRow feedback="draft" :row="projectionLeadInfoRow()" :index="1"
                :disabled="!editable || !!state.drag || !!state.layerDrag || state.draft.leadIndicator !== true" :save-value="(index, value) => setProjectionLeadInfo(value)" />
              <h5 class="gx-layout__display-group">Camera</h5>
              <GalaxySettingRow feedback="draft" :row="switchRow('Show Camera on Blind-Spot Warning', state.draft.blindSpotCamera === true)" :index="0"
                :disabled="!editable || !!state.drag || !!state.layerDrag || !projectionHasPipWidget" :save-value="(index, value) => setProjectionDisplay('blindSpotCamera', value)" />
              <p v-if="!projectionHasPipWidget" class="gx-note">Add a left or right Adj Spot Camera widget to enable this option.</p>
              <GalaxySettingRow feedback="draft" :row="switchRow('Large UI Gamma Effect', state.draft.largeUiGammaTrial)" :index="1"
                :disabled="!editable || !!state.drag || !!state.layerDrag" :save-value="(index, value) => setLargeUiGammaTrial(value)" />
              <p class="gx-note">The large UI road-camera color effect on StarPort (not shown in the preview).</p>
            </section>
            </section>
          </div>
        </template>
      </template>
      <GxDialog v-if="state.removeConfirm && profile" labelledby="gx-layout-remove-title" describedby="gx-layout-remove-body" alert @close="cancelRemove">
        <div><h3 id="gx-layout-remove-title">Remove {{ profile.widgets[state.removeConfirm]?.label }}?</h3>
          <p id="gx-layout-remove-body">Remove this widget from the {{ projection ? 'StarPort' : state.profile === 'large' ? 'Big' : 'Small' }} layout? You can add it again from Inactive Widgets.</p></div>
        <template #actions>
          <button type="button" class="gx-btn gx-btn--text" @click="cancelRemove">Cancel</button>
          <button type="button" class="gx-btn gx-btn--danger" @click="confirmRemove">Remove widget</button>
        </template>
      </GxDialog>
      <GxDialog v-if="state.pipUnlockConfirm" labelledby="gx-layout-pip-unlock-title" describedby="gx-layout-pip-unlock-body" alert @close="cancelCameraUnlock">
        <div><h3 id="gx-layout-pip-unlock-title">Unlock {{ profile?.widgets[state.pipUnlockConfirm]?.label }}?</h3>
          <p id="gx-layout-pip-unlock-body">Warning: moving other widgets on top of this Adj Spot Camera may block your view of the Adj Spot Camera. Are you sure?</p></div>
        <template #actions>
          <button type="button" class="gx-btn gx-btn--text" @click="cancelCameraUnlock">Cancel</button>
          <button type="button" class="gx-btn gx-btn--danger" @click="confirmCameraUnlock">Unlock</button>
        </template>
      </GxDialog>
      <GxDialog v-if="modalLeavePrompt" class="gx-layout__leave-dialog" :inert="busy" labelledby="gx-layout-leave-title" describedby="gx-layout-leave-body" alert @close="cancelLeave">
        <div class="gx-layout__leave-copy"><h3 id="gx-layout-leave-title">Leave without saving your changes?</h3>
          <p id="gx-layout-leave-body">Save your {{ projection ? 'StarPort' : 'comma' }} layout before leaving, keep editing, or discard this draft.</p></div>
        <GxNotice v-if="state.error" tone="danger">{{ state.error }}</GxNotice>
        <div class="gx-layout__leave-actions">
          <button type="button" class="gx-btn gx-btn--text" @click="cancelLeave">Keep editing</button>
          <button type="button" class="gx-btn gx-btn--danger" @click="leave(state.discard)">Discard and leave</button>
          <button type="button" class="gx-btn" :disabled="!saveAvailable" @click="saveAndLeave">{{ state.status === 'saving' ? 'Saving…' : 'Save changes' }}</button>
        </div>
      </GxDialog>
    </section>`
