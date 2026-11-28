window.VSBallots = {
  data() {
    return {
      rows: [], traces: [], err: "", msg: "",
      filter: { proposal_id: 1, address: "" },
      form: { code: "", proposal_id: 1, voter: "0xBBB2", choice: "yes", note: "" },
    };
  },
  async mounted(){ await this.load(); await this.loadTraces(); },
  methods: {
    async load(){ try{ this.rows = await VSApi.ballots(); this.err=""; } catch(e){ this.err=e.message; } },
    async loadTraces(){
      try{
        this.traces = await VSApi.contention(this.filter.proposal_id, this.filter.address);
      } catch(e){ this.err=e.message; }
    },
    async cast(){
      try{
        await VSApi.castBallot(this.form);
        this.msg = "正式票已落；同址第二票整笔拒写，只留争用痕。";
        this.err = "";
        await this.load(); await this.loadTraces();
      } catch(e){
        this.err = e.message; this.msg = "";
        await this.load(); await this.loadTraces();
      }
    },
  },
  template: `
  <div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="msg ok" v-if="msg">{{ msg }}</div>
    <div class="panel">
      <h2>投票 · 同址双票互斥</h2>
      <div class="form-row">
        <div class="field"><label>票号</label><input v-model="form.code" /></div>
        <div class="field"><label>提案 ID</label><input type="number" v-model.number="form.proposal_id" /></div>
        <div class="field"><label>投票地址</label><input v-model="form.voter" /></div>
        <div class="field"><label>选择</label>
          <select v-model="form.choice"><option>yes</option><option>no</option><option>abstain</option></select>
        </div>
      </div>
      <button class="btn" @click="cast">提交选票</button>
      <p class="msg">同一提案同一地址只允许一笔正式票；第二笔整笔拒写，正式票面零增，只落「同址双票互斥」争用/拒写痕。</p>
    </div>
    <div class="panel">
      <h2>双栏核对：正式票面 · 争用痕</h2>
      <div class="form-row">
        <div class="field"><label>提案 ID</label><input type="number" v-model.number="filter.proposal_id" /></div>
        <div class="field"><label>地址（可空）</label><input v-model="filter.address" /></div>
      </div>
      <button class="btn ghost" @click="loadTraces">刷新争用痕</button>
      <div class="two-col">
        <div>
          <h2>正式票面</h2>
          <div class="table-wrap">
            <table>
              <thead><tr><th>票号</th><th>提案</th><th>地址</th><th>选择</th><th>算力</th></tr></thead>
              <tbody>
                <tr v-for="r in rows" :key="r.id">
                  <td>{{ r.code }}</td><td>{{ r.proposal_id }}</td><td>{{ r.voter }}</td><td>{{ r.choice }}</td><td>{{ r.power }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <h2>争用痕</h2>
          <div class="table-wrap">
            <table>
              <thead><tr><th>票号</th><th>地址</th><th>理由</th><th>明细</th></tr></thead>
              <tbody>
                <tr v-for="t in traces" :key="t.id">
                  <td>{{ t.code }}</td><td>{{ t.address }}</td><td>{{ t.reason }}</td><td>{{ t.detail }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="msg" v-if="!traces.length">暂无争用/拒写痕。</p>
        </div>
      </div>
    </div>
  </div>`
};
