from pc_optimizer.game_orientation import fit_rectangle, StableTransition, GameOrientationManager


def test_fit_preserves_aspect_on_negative_origin_portrait():
    x,y,w,h=fit_rectangle((-1080,-399,0,1521),(1920,1080))
    assert w==1080 and abs(w/h-16/9)<.003
    assert -1080<=x and x+w<=0 and -399<=y and y+h<=1521


def test_drag_debounce_and_no_repeated_force_resize():
    t=StableTransition();identity=(1,2,3);target=('portrait',(-1080,0,0,1920),'fit')
    assert not t.ready(identity,target,0)
    assert not t.ready(identity,target,.5)
    assert t.ready(identity,target,.7)
    t.mark(identity,target)
    assert not t.ready(identity,target,50)
    second=('landscape',(0,0,1920,1080),'fit')
    assert not t.ready(identity,second,51,dragging=True)
    assert not t.ready(identity,second,52)
    assert t.ready(identity,second,53)


def test_config_original_is_preserved_across_multiple_changes(tmp_path):
    p=tmp_path/'video.txt';p.write_text('original')
    manager=GameOrientationManager();manager._write_config(p,'portrait');manager._write_config(p,'landscape')
    assert p.read_text()=='landscape'
    assert p.with_name('video.txt.pcoptimizer-original').read_text()=='original'
