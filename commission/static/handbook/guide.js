'use strict';
const video=document.querySelector('video');
const time=s=>`${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,'0')}`;
{
 const chapters=window.COMMISSION_CHAPTERS||[];
 for(const chapter of chapters){const b=document.createElement('button');b.textContent=`${time(chapter.start)} · ${chapter.title}`;b.addEventListener('click',()=>{video.currentTime=chapter.start;video.play().catch(()=>{});video.scrollIntoView({behavior:'smooth',block:'center'})});document.querySelector('#chapters').append(b)}
}
document.querySelector('#search').addEventListener('input',e=>{const q=e.target.value.trim().toLowerCase();document.querySelectorAll('aside a').forEach(a=>{const section=document.querySelector(a.getAttribute('href'));a.hidden=Boolean(q&&!section.textContent.toLowerCase().includes(q))})});
document.querySelector('#print').addEventListener('click',()=>window.print());
