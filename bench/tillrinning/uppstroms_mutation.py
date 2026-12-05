import subprocess, sys, shutil
SRC='/home/claude/wt-p1c/src/sankgraf/uppstroms.py'
orig=open(SRC).read()
M={k:v for k,v in {
 'overfall_utifran_bort': ("            extra[mal_id] = extra.get(mal_id, 0.0) + v_\n", "            pass\n"),
 'i_rutan_dubbelt': ("            & ~i_rutan_rot[kalla_rot]\n", ""),
 'mottagare_som_utlopp': ("        if m >= 0 and not vald_rot[m]:\n            nedstroms[m] = True\n", "        pass\n"),
 'dynamik_graf': ("        return replace(graf, noder=noder)\n\n    def efter_fyllning", "        return graf\n\n    def efter_fyllning"),
 'ram': ("    gp = _granspar(ram_ct, ram_akt, ram_z, kb_ram, anvand_rust)", "    gp = _granspar(ct2.astype(ct_typ), aktiv, eff_z, kb, anvand_rust)"),
 'ut_celler': ("        ct[ut_celler] = np.where(ok, n_w + del_f[slut], HAV_NOD_ID)", "        ct[ut_celler] = HAV_NOD_ID"),
 'ringkontroll': ("    if not np.array_equal(aktiv[ring], aF[ring]) or not np.array_equal(  # ringkontroll", "    if False and (not np.array_equal(aktiv[ring], aF[ring])) and not np.array_equal(  # ringkontroll"),
 'delning': ("    nyckel = np.where(in_rutan, slut_o, -1 - ct_o.ravel())", "    nyckel = -1 - ct_o.ravel()"),
 'utokning': ("        extra |= nya\n", "        break\n"),
}.items() if k in sys.argv[1:] or len(sys.argv)==1}
res={}
for namn,(a,b) in M.items():
    assert orig.count(a)>=1, namn
    open(SRC,'w').write(orig.replace(a,b,1))
    try:
        r=subprocess.run([sys.executable,'-m','pytest','-q','-x','tests/sankgraf/test_uppstroms.py','tests/karna/test_uppstroms_p1c.py','-p','no:cacheprovider'],cwd='/home/claude/wt-p1c',capture_output=True,text=True,env={'PYTHONPATH':'/home/claude/wt-p1c/src','PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/root'},timeout=600)
        last=r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-200:]
    finally:
        open(SRC,'w').write(orig)
    res[namn]=last; print(namn,'->',last, flush=True)
